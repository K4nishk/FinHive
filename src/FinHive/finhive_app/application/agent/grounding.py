"""KCH-250: grounding PROXIES for an Ask FinHive turn.

PROXIES -- definitions differ from RAGAS; thresholds are not RAGAS-comparable.
Every public score/key ends in `_proxy` so nobody mistakes one for the RAGAS
metric of the same name.

Pure and stdlib-only (plus `TOKEN_RE`/`MONEY_RE` from the tokeniser and the
trace/completion types). No floats anywhere in an output: ratios are
`Decimal` quantised to 4 places (`ROUND_HALF_UP`) and travel as `str`.

What each proxy measures
- `faithfulness_proxy(raw_answer, context)`: the share of checkable FACTS in
  the model's RAW answer (tokens, reference ids, dates, counts, rates) that
  also appear in the turn's tool context. Money is never a fact: a raw money
  rendering is a LEAK (`raw_money_leak`), reported separately. A
  fact-free answer scores 1 (0/0 -> 1, vacuously faithful).
- `context_precision_proxy` / `context_recall`: set overlap of the reference
  ids a `query_securities` call returned against ground truth. Both are exposed;
  KCH-249 gates on both (R4).
- `trace_relevancy_proxy`: did the tool calls target the asked entity,
  metric and period; did the agent touch an entity it should have asked
  about (`wrong_entity`).

Production vs evals (R2). `production_scores` fills ONLY `faithfulness_proxy`
and `raw_money_leak` (plus counts/kinds): the other two need ground truth
and are `None` there, computed by the eval harness. Production context is
THIS turn's OBSERVATION and PROPOSAL payloads only (R3), so a token the user
typed (Q/N) or a fact carried over from a prior turn scores as unsupported: a
documented false-negative rate, not a leak.

grounding never sees the TokenMap (R6). The answer it scores is the model's
raw text, tokens intact; a caller that needs real values detokenises first.
`unsupported_kinds` carries kinds only, never values (R8).
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from typing import Any

from finhive_app.application.agent.llm_port import Completion
from finhive_app.application.agent.tokeniser import MONEY_RE, TOKEN_RE
from finhive_app.application.agent.trace import TraceEvent, TraceKind

# 6: with both lists read, a figure tied to one list must be that list's own (Q225);
# 5: a month span must match the turn's `months` (Q55), years 1-10 (N2), no hyphen compound (S2);
# 4: only a standard span is no fact (Q54); 3: spans (Q53); 2: dates (Q42)
GROUNDING_VERSION = "6"

_FOUR_DP = Decimal("0.0001")
_ONE = Decimal(1)


def _q(value: Decimal) -> Decimal:
    return value.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)


class FactKind(str, Enum):
    REF_ID = "ref_id"
    AMOUNT_TOKEN = "amount_token"  # noqa: S105 - a kind name, not a secret
    NAME_TOKEN = "name_token"  # noqa: S105 - a kind name, not a secret
    DATE = "date"
    COUNT = "count"
    RATE = "rate"


@dataclass(frozen=True)
class Fact:
    kind: FactKind
    value: str


@dataclass(frozen=True)
class _Mark:
    """Where an amount token or a count stands in the answer."""

    start: int
    end: int
    fact: Fact


@dataclass(frozen=True)
class Ratio:
    hits: int
    total: int

    @property
    def value(self) -> Decimal:
        """hits/total to 4dp; total == 0 -> 1 (vacuous, documented)."""
        if self.total == 0:
            return _q(_ONE)
        return _q(Decimal(self.hits) / Decimal(self.total))

    @property
    def text(self) -> str:
        return format(self.value, "f")


# --- extraction -------------------------------------------------------------

# "[Dd]?": a deposit's id starts with D (`DEPOSIT_REFERENCE_PREFIX`). A lower-case d is read
# too and stored in upper case, so an invented "d2026_12_99" never passes as no fact.
_REF_ID_RE = re.compile(r"(?<![\w])[Dd]?\d{4}_\d{2}_\d+(?![\w])")
_ISO_DATE_RE = re.compile(r"(?<![\w])(\d{4})-(\d{2})-(\d{2})(?![\w])")
_DMY_DATE_RE = re.compile(r"(?<![\w.,/-])(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?![\w])")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH_SRC = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_LONG_DATE_RE = re.compile(
    r"(?<![\w])(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+" + _MONTH_SRC + r"\.?,?\s+(\d{4})(?![\w])",
    re.IGNORECASE,
)
# "July 1, 2026": month first, with a year. Matched before the no-year forms so a year is
# never dropped (a full date keeps the exact-date rule) and its day is never read as a count.
_MONTH_FIRST_DATE_RE = re.compile(
    r"(?<![\w])" + _MONTH_SRC + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?,?\s+(\d{4})(?![\w])",
    re.IGNORECASE,
)
# A day and month with NO year ("1 July", "1st of July", "July 1", "Jul 1st"): a DATE fact
# whose value is "--MM-DD" (ISO 8601's year-less form). Matched after every dated form, after
# the money and rate passes and before the count pass, so its digits are never read as a count
# (Q42). Review fix B2: "In September 30 securities" holds a COUNT next to a month word, so a bare
# day is a date only where the date ENDS (end of text, punctuation, a dash, or a function word);
# an ordinal ("1st", "30th") marks a date by itself, and "of" is allowed only after one. Any
# other phrasing reads as a count, which the ground step checks: it fails closed.
_DATE_END = (
    r"(?=\s*(?:$|[,.;:!?)\]\u2013\u2014-]|(?:to|and|or|at|for|on|in|by|from|is|was|will"
    r"|when|with|till|until|through|onwards?|the)\b))"
)
_DAY_MONTH_RE = re.compile(
    r"(?<![\w.,/])(?<!\d-)(\d{1,2})(?:(st|nd|rd|th)(?:\sof)?)?\s" + _MONTH_SRC + r"(?![\w])"
    r"(?(2)|" + _DATE_END + r")",
    re.IGNORECASE,
)
_MONTH_DAY_RE = re.compile(
    r"(?<![\w])" + _MONTH_SRC + r"(?![\w])\.?\s(\d{1,2})(st|nd|rd|th)?(?![\w%]|[.,]\d|\s?%)"
    r"(?(3)|" + _DATE_END + r")",
    re.IGNORECASE,
)
_PARTIAL = "--"  # a year-less DATE fact reads "--07-01"
# A day and month is valid when SOME year has it, so 29 February is valid (a leap year has
# one) and 31 June is not.
_LEAP_YEAR = 2000
# What a consumed span becomes. Not whitespace, so a blanked token, id or amount cannot let
# the words on either side of it join into one date ("5 G002 July" is not 5 July).
_GAP = "\x00"
# A span of time ("12 months", "30 days", "2 weeks", "5 years", "12-month", "a 3-month
# extension") is consumed after the money, rate and date passes and before the count pass, so
# "Rs 5 months" is still money, "12 % for 3 months" still a rate and "1 July for 3 months" still
# a date. Only the number glued to the unit is consumed: "12 securities in the next 12 months" keeps
# its "12 securities", and "In 12 months 5 securities" keeps its "5 securities". A longer word ("5
# yearly reports") is not a unit, and neither is a hyphen compound ("12 month-end reports", "30
# day-old drafts"): its number stays a count (review 2, S2). Owner decision Q54: a duration is
# supported ONLY when it is a standard calendar span (`_STANDARD_SPANS`) and then it is no
# fact; any other duration ("5 days left", "17 months") becomes a COUNT fact, so it is
# supported only when its number is in the question or a tool result, like any count. Owner
# decision Q55: when a tool result carries `months`, a month span must also match one of its
# values (`_context_durations`), or it is an unsupported count.
_DURATION_RE = re.compile(
    r"(?<![\w.,])(\d+(?:\.\d+)?)[\s-](day|week|month|year)s?(?![\w%]|-\w)", re.IGNORECASE
)
_STANDARD_SPANS = {
    "day": frozenset({"7", "14", "30"}),
    "week": frozenset({"1", "2", "3", "4"}),
    "month": frozenset({"1", "3", "6", "12"}),
    # The ledger caps a period at 10 years (`Months` in tools/args.py), so 1 to 10 whole years.
    "year": frozenset(str(n) for n in range(1, 11)),
}
# The ledger's own duration fields (Q55): unit -> the tool-result key that carries it.
_DURATION_KEYS = {"months": "month"}
_RATE_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?%")
_COUNT_RE = re.compile(r"(?<![\w.,])\d+(?:\.\d+)?(?![\w%]|[.,]\d)")
_NUMERIC_LEAF_RE = re.compile(r"\d+(?:\.\d+)?")
_YEAR_MIN, _YEAR_MAX = 1900, 2099
_NUMERIC_KINDS = (FactKind.COUNT, FactKind.RATE)
_INVALID = "invalid:"


def _context_durations(context: Iterable[Any]) -> dict[str, frozenset[str]]:
    """unit -> the values a tool result gives under a duration key (`months`), at any depth.
    A number or a numeric string counts; a bool, None or other text is no duration."""
    out: dict[str, set[str]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                unit = _DURATION_KEYS.get(key)
                if (
                    unit
                    and not isinstance(value, bool)
                    and isinstance(value, (int, Decimal, str))
                    and _NUMERIC_LEAF_RE.fullmatch(str(value))
                ):
                    out.setdefault(unit, set()).add(_num(str(value)))
                walk(value)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for value in node:
                walk(value)

    for item in context:
        walk(item)
    return {unit: frozenset(values) for unit, values in out.items()}


def _num(text: str) -> str:
    """Canonical fixed-point text: "12.00" -> "12", "100" -> "100" (never 1E+2)."""
    return format(Decimal(text).normalize(), "f")


def _is_standard_span(number: str, unit: str) -> bool:
    """A standard calendar span (Q54): 7, 14 or 30 days; 1 to 4 weeks; 1, 3, 6 or 12
    months; 1 to 10 whole years."""
    return number in _STANDARD_SPANS[unit]


def _date_fact(year: str, month: int, day: str, raw: str) -> Fact:
    try:
        return Fact(FactKind.DATE, date(int(year), month, int(day)).isoformat())
    except ValueError:
        return Fact(FactKind.DATE, _INVALID + raw)


def _month_number(word: str) -> int:
    return _MONTHS.index(word[:3].lower()) + 1


def _partial_date_fact(month_word: str, day: str, raw: str) -> Fact | None:
    """The "--MM-DD" fact for a day and month with no year, an invalid one when no year
    has that day ("31 June"), or None for the verb "may" (a lowercase "may" is a word,
    not a month, unless a year follows it)."""
    if month_word == "may":
        return None
    month = _month_number(month_word)
    try:
        date(_LEAP_YEAR, month, int(day))
    except ValueError:
        return Fact(FactKind.DATE, _INVALID + raw)
    return Fact(FactKind.DATE, f"{_PARTIAL}{month:02d}-{int(day):02d}")


def _blank(rx: re.Pattern[str], text: str, on_match: Any) -> str:
    """Blank every span `on_match` consumed; a callback that returns False leaves its
    span for the passes that follow."""

    def repl(m: re.Match[str]) -> str:
        if on_match(m) is False:
            return m.group()
        return _GAP * len(m.group())

    return rx.sub(repl, text)


def _scan(
    text: str,
    spans: list[tuple[str, str]] | None = None,
    marks: list[_Mark] | None = None,
) -> tuple[list[Fact], bool]:
    """(facts in first-seen order, raw_money_leak). Each pass blanks the spans
    it consumed so a later pass cannot re-read them. A standard span is no fact; when
    `spans` is given it collects each one as (number, unit) for the Q55 check.
    `marks` collects where each amount token and count stands (a blanked span keeps its length)."""
    facts: list[Fact] = []

    def token(m: re.Match[str]) -> None:
        v = m.group()
        if v.startswith("AMOUNT_"):
            facts.append(Fact(FactKind.AMOUNT_TOKEN, v))
            if marks is not None:
                marks.append(_Mark(m.start(), m.end(), facts[-1]))
        elif v[0] in "BDG":  # Q/N are user-typed, not facts
            facts.append(Fact(FactKind.NAME_TOKEN, v))

    text = _blank(TOKEN_RE, text, token)
    text = _blank(_REF_ID_RE, text, lambda m: facts.append(Fact(FactKind.REF_ID, m[0].upper())))
    text = _blank(
        _ISO_DATE_RE, text,
        lambda m: facts.append(_date_fact(m[1], int(m[2]), m[3], m.group())),
    )
    text = _blank(
        _DMY_DATE_RE, text,
        lambda m: facts.append(_date_fact(m[3], int(m[2]), m[1], m.group())),
    )
    text = _blank(
        _LONG_DATE_RE, text,
        lambda m: facts.append(
            _date_fact(m[3], _month_number(m[2]), m[1], m.group())
        ),
    )
    text = _blank(
        _MONTH_FIRST_DATE_RE, text,
        lambda m: facts.append(
            _date_fact(m[3], _month_number(m[1]), m[2], m.group())
        ),
    )

    # Money and rates come BEFORE the year-less dates, so "July 5 lakh", "Rs 25 March" and
    # "July 12 %" stay an amount and a rate and never become a date (review fix B1).
    leak = MONEY_RE.search(text) is not None
    text = MONEY_RE.sub(lambda m: _GAP * len(m.group()), text)

    text = _blank(_RATE_RE, text, lambda m: facts.append(Fact(FactKind.RATE, _num(m[1]))))

    def partial(month_word: str, day: str, m: re.Match[str]) -> bool:
        fact = _partial_date_fact(month_word, day, m.group())
        if fact is None:
            return False
        facts.append(fact)
        return True

    text = _blank(_DAY_MONTH_RE, text, lambda m: partial(m[3], m[1], m))
    text = _blank(_MONTH_DAY_RE, text, lambda m: partial(m[1], m[2], m))

    def duration(m: re.Match[str]) -> None:
        number = _num(m[1])
        if not _is_standard_span(number, m[2].lower()):
            facts.append(Fact(FactKind.COUNT, number))
        elif spans is not None:
            spans.append((number, m[2].lower()))

    text = _blank(_DURATION_RE, text, duration)

    def count(m: re.Match[str]) -> None:
        v = m.group()
        if not (v.isdigit() and len(v) == 4 and _YEAR_MIN <= int(v) <= _YEAR_MAX):
            facts.append(Fact(FactKind.COUNT, _num(v)))
            if marks is not None:
                marks.append(_Mark(m.start(), m.end(), facts[-1]))

    _blank(_COUNT_RE, text, count)
    return facts, leak


def extract_facts(raw_text: str) -> tuple[Fact, ...]:
    """The checkable facts in `raw_text`, deduplicated, first-seen order."""
    return tuple(dict.fromkeys(_scan(raw_text)[0]))


def raw_money_leak(raw_text: str) -> bool:
    """True when `raw_text` renders a money amount (MONEY_RE), tokens,
    reference ids and dates excluded."""
    return _scan(raw_text)[1]


def _leaves(node: Any) -> Iterable[Any]:
    if isinstance(node, Mapping):
        for v in node.values():
            yield from _leaves(v)
    elif isinstance(node, (list, tuple, set, frozenset)):
        for v in node:
            yield from _leaves(v)
    else:
        yield node


def _is_full_date(value: str) -> bool:
    return not value.startswith((_INVALID, _PARTIAL))


def context_facts(context: Iterable[Any]) -> frozenset[Fact]:
    """Every fact in the tool context, over every string leaf. int/Decimal
    leaves and pure-numeric strings are COUNTs. COUNT and RATE are compared by
    numeric value, so a numeric fact is stored under both kinds. A DATE is also
    stored as its day and month alone ("--07-01"), which is what a year-less date
    in an answer is checked against."""
    out: set[Fact] = set()
    for leaf in _leaves(list(context)):
        if isinstance(leaf, bool) or leaf is None:
            continue
        if isinstance(leaf, (int, Decimal)):
            out.add(Fact(FactKind.COUNT, _num(str(leaf))))
        elif isinstance(leaf, str):
            if _NUMERIC_LEAF_RE.fullmatch(leaf):
                out.add(Fact(FactKind.COUNT, _num(leaf)))
            else:
                out.update(_scan(leaf)[0])
    for fact in [f for f in out if f.kind in _NUMERIC_KINDS]:
        out.update(Fact(k, fact.value) for k in _NUMERIC_KINDS)
    # A date with a year also supports the same day and month in any year (Q42).
    for fact in [f for f in out if f.kind is FactKind.DATE and _is_full_date(f.value)]:
        out.add(Fact(FactKind.DATE, _PARTIAL + fact.value[5:]))
    return frozenset(out)


# --- which list a figure belongs to -----------------------------------------

# The keys the read tools use for each list (Q225), and the values of their `list` argument.
_SECURITY, _DEPOSIT = "security_list", "deposit_list"
_LISTS = (_SECURITY, _DEPOSIT)


def _list_of(result: Mapping[str, Any]) -> str | None:
    """The list a flat result belongs to: its own `list` value, else its reference ids (a
    deposit's starts with D). None when it shows neither, or ids of both lists."""
    named = result.get("list")
    if named in _LISTS:
        return str(named)
    ids = [result.get("ref_id"), *(result.get("ref_ids") or ())]
    ids += [i.get("ref_id") for i in result.get("items") or () if isinstance(i, Mapping)]
    kinds = {
        _DEPOSIT if i[0] in "Dd" else _SECURITY
        for i in ids
        if isinstance(i, str) and _REF_ID_RE.fullmatch(i)
    }
    return kinds.pop() if len(kinds) == 1 else None


def _facts_by_list(context: Iterable[Any]) -> dict[str, frozenset[Fact]]:
    """list -> the facts that may support a figure said of it: its own results, plus what no
    result ties to a list (the question, today's date). Empty unless BOTH lists are there. An
    amount that was only formatted has its source elsewhere, so that result supports none."""
    own: dict[str, list[Any]] = {}
    shared: list[Any] = []
    for item in context:
        if not isinstance(item, Mapping):
            shared.append(item)
        elif any(name in item for name in _LISTS):
            for name in _LISTS:
                if name in item:
                    own.setdefault(name, []).append(item[name])
            shared.append({k: v for k, v in item.items() if k not in _LISTS})
        elif (name := _list_of(item)) is not None:
            own.setdefault(name, []).append(item)
        elif "formatted" not in item:
            shared.append(item)
    if len(own) < len(_LISTS):
        return {}
    return {name: context_facts([*results, *shared]) for name, results in own.items()}


# A tie is read only from plain shapes; anything else stays untied and is checked against the
# whole context as before, so a correct answer is not refused for its wording.
_LIST_WORD_RE = re.compile(r"\b(?:(securit(?:y|ies))|deposits?)\b", re.IGNORECASE)
_FIGURE = r"AMOUNT_\d+|[BDGQN]\d{3}|\d+(?:\.\d+)?%?"
_PLAIN = (
    r"overdue|active|pending|undated|outstanding|current|currently|open|due|the|your|a|an|all"
    r"|is|are|was|were|has|have|had|of|for|in|on|across|from|under|held|total|totals|totall?ing"
    r"|worth|list|ledger|book|side|entries|count|number|amount|value|exposure|sum|figure|principal"
    r"|interest|it|that|which|there|to|at|only|just|now|still|also|come|comes|stand|stands"
)
_FORWARD_RE = re.compile(rf"(?:[\s*]|(?:{_PLAIN}|{_FIGURE})\b%?)*", re.IGNORECASE)
_BACKWARD_RE = re.compile(
    r"(?:[\s*:=(\u2013\u2014-]|,\s*(?=AMOUNT_|total|worth|with\b)"
    rf"|(?:{_PLAIN}|with|show|shows|showing|{_FIGURE})\b%?)*",
    re.IGNORECASE,
)
# "Deposits:", "Overdue deposits in total -": a label that governs the rest of its sentence.
_LABEL_RE = re.compile(rf"(?:[\s*()]|(?:{_PLAIN})\b)*(?:[:\u2013\u2014]|\s-\s)", re.IGNORECASE)
# "For your deposits, ...": the words before the list word, then a comma after it.
_INTRO_RE = re.compile(
    rf"\b(?:for|in|on|among|across|from|under|within)\s(?:[\s*]|(?:{_PLAIN}|{_FIGURE})\b)*$",
    re.IGNORECASE,
)
_INTRO_END_RE = re.compile(r"[\s*]*(?:(?:list|ledger|book|side)\b[\s*]*)?,", re.IGNORECASE)
# Words after which a label no longer governs, or that set the named list aside.
_CONTRAST_RE = re.compile(
    r"\b(?:other|both|combined|together|overall|compared|versus|vs|against|than|while|whereas"
    r"|but|unlike|not|no|excluding|except|without|besides|apart|aside|outside|neither|nothing"
    r"|none|beyond|separate|separately|above)\b",
    re.IGNORECASE,
)
_REACH = 80  # characters: a list word further from the figure than this is no clear tie
# "securities and overdue deposits": one subject, so no figure is tied to either word.
_PAIR_RE = re.compile(
    r"(?:[\s,/&+()*-]|(?:and|or|nor|then|plus|versus|vs|the|your|overdue|active|pending)\b)*",
    re.IGNORECASE,
)
_WITHIN_RE = re.compile(r"\s+(?:in|on|from|under|of|within)\s+(?:(?:the|your)\s+)?", re.IGNORECASE)
_DEPOSIT_ID_RE = re.compile(r"(?<![\w])[Dd]\d{4}_\d{2}_\d+(?![\w])")
# An entry of the list that is not the named one: what follows it is no longer about that list.
_OTHER_ID_RE = {
    _SECURITY: _DEPOSIT_ID_RE,
    _DEPOSIT: re.compile(r"(?<![\w])\d{4}_\d{2}_\d+(?![\w])"),
}
_SENTENCE_RE = re.compile(r"(?:[^.!?;]|[.!?;](?!\s|$))+")
_BULLET_RE = re.compile(r"(\s*)(?:[-*+\u2022]|\d+[.)])\s+")
_EMPHASIS_RE = re.compile(r"\*\*|__|`")


@dataclass(frozen=True)
class _Mention:
    """A list word; `name` is None where it does not say which list a figure is from."""

    start: int
    end: int
    kind: str
    name: str | None


def _mentions(text: str) -> list[_Mention]:
    found = [
        (m.start(), m.end(), _SECURITY if m[1] else _DEPOSIT) for m in _LIST_WORD_RE.finditer(text)
    ]
    unclear: set[int] = set()
    for i, ((_, end, kind), (start, _, after)) in enumerate(zip(found, found[1:], strict=False)):
        if kind == after:
            continue
        if _PAIR_RE.fullmatch(text, end, start):
            unclear |= {i, i + 1}
        elif kind == _SECURITY and _WITHIN_RE.fullmatch(text, end, start):
            unclear.add(i)  # "2 securities in the deposits list": the word is used for any entry
    if _DEPOSIT_ID_RE.search(text):  # "security D2026_03_4": the same loose use of the word
        unclear |= {i for i, found_word in enumerate(found) if found_word[2] == _SECURITY}
    return [
        _Mention(start, end, kind, None if i in unclear else kind)
        for i, (start, end, kind) in enumerate(found)
    ]


def _leads_to(text: str, end: int, word: _Mention) -> bool:
    """A figure that ends at `end` is said of `word`: "7 overdue deposits", "7 (deposits)"."""
    if word.start - end > _REACH:
        return False
    if text[end:word.start].strip() == "(":
        return text.startswith(")", word.end)
    return _FORWARD_RE.fullmatch(text, end, word.start) is not None


def _sentence_ties(text: str, marks: Sequence[_Mark]) -> dict[_Mark, set[str]]:
    """The list(s) the words of one sentence tie each mark to. `marks` count from `text`."""
    out: dict[_Mark, set[str]] = {m: set() for m in marks}
    if re.search(r"\brespectively\b", text, re.IGNORECASE):
        return out
    words = _mentions(text)

    def lone(first: _Mention, second: _Mention, kind: FactKind) -> bool:
        """The other list is named beside this one with no such figure between them, so the
        figure may be for the two of them ("7 securities and 2 deposits, AMOUNT_1")."""
        return first.kind == second.kind or any(
            first.end <= m.start < second.start for m in marks if m.fact.kind is kind
        )

    for mark in marks:
        kind = mark.fact.kind
        after = [w for w in words if w.start >= mark.end]
        if after and after[0].name and _leads_to(text, mark.end, after[0]):
            alone = len(after) == 1 or lone(after[0], after[1], kind)
            if kind is FactKind.COUNT or alone:
                out[mark].add(after[0].name)
        before = [w for w in words if w.end <= mark.start]
        if not before or not before[-1].name:
            continue
        word = before[-1]
        lead_in = text[max(0, word.start - _REACH):word.start]
        if _CONTRAST_RE.search(" ".join(lead_in.split()[-4:])):
            continue
        if len(before) > 1 and not lone(before[-2], word, kind):
            continue
        if _OTHER_ID_RE[str(word.name)].search(text, word.end, mark.start):
            continue
        label = _LABEL_RE.match(text, word.end, mark.start)
        if label is None and _INTRO_RE.search(lead_in):
            label = _INTRO_END_RE.match(text, word.end, mark.start)
        near = mark.start - word.end <= _REACH
        if (near and _BACKWARD_RE.fullmatch(text, word.end, mark.start)) or (
            label and not _CONTRAST_RE.search(text, label.end(), mark.start)
        ):
            out[mark].add(str(word.name))
    return out


def _only_list(text: str) -> str | None:
    """The one list `text` names, or None."""
    names = {w.name for w in _mentions(text)}
    return names.pop() if len(names) == 1 else None


def _heading_list(text: str) -> str | None:
    """The list of a line that is only a heading ("## Overdue deposits", "- Deposits:")."""
    rest = _LIST_WORD_RE.sub(" ", text)
    if re.fullmatch(rf"(?:[\s#*:+\u2022-]|(?:{_PLAIN})\b)*", rest, re.IGNORECASE):
        return _only_list(text)
    return None


def _figure_ties(answer: str, marks: Sequence[_Mark]) -> Iterable[tuple[Fact, str]]:
    """(fact, list) for each count or amount token the answer clearly ties to ONE list: by its
    sentence, by a table's row or column, or by the heading above a bullet, a table or the
    first line under it."""
    text = _EMPHASIS_RE.sub(lambda m: " " * len(m[0]), answer)
    heading: str | None = None
    heading_indent = -1  # a bullet used as a heading governs only the bullets under it
    fresh = False  # the heading is the line just above
    columns: list[str | None] | None = None  # None outside a table
    offset = 0
    for line in text.split("\n"):
        start, offset = offset, offset + len(line) + 1
        bullet = _BULLET_RE.match(line)
        number_end = bullet.end() if bullet else 0  # "1." numbers the line; it is no figure
        here = [
            _Mark(m.start - start, m.end - start, m.fact)
            for m in marks
            if start + number_end <= m.start < start + len(line)
        ]
        in_table = "|" in line
        if not in_table:
            columns = None
            if not line.strip():
                continue
            first, fresh = fresh and heading_indent < 0, False
            if len(bullet[1]) <= heading_indent if bullet else not first:
                heading = None
            if not here and (found := _heading_list(line)):
                heading, heading_indent = found, len(bullet[1]) if bullet else -1
                fresh = True
                continue
        words = _mentions(line)
        cands: dict[_Mark, set[str]] = {m: set() for m in here}
        if heading and not _CONTRAST_RE.search(line) and all(w.name == heading for w in words) and (
            not _OTHER_ID_RE[heading].search(line)
        ):
            for names in cands.values():
                names.add(heading)
        if in_table:
            cells = line.split("|")
            if columns is None:
                named = [_only_list(c) for c in cells]
                columns = named if set(_LISTS) <= set(named) else []
            labels = {
                name
                for cell in cells
                if not re.search(r"\d", cell) and (name := _only_list(cell))
            }
            row = labels.pop() if len(labels) == 1 else None
            if row == _SECURITY and _DEPOSIT_ID_RE.search(line):
                row = None
            for mark in here:
                at = line.count("|", 0, mark.start)
                if not "".join(cells[:at]).strip():
                    cands[mark].clear()  # the first cell names or numbers the row
                    continue
                column = columns[at] if at < len(columns) else None
                cands[mark] |= {name for name in (row, column) if name}
        for part in re.finditer(r"[^|]+", line):
            for piece in _SENTENCE_RE.finditer(line, part.start(), part.end()):
                inside = {
                    _Mark(m.start - piece.start(), m.end - piece.start(), m.fact): m
                    for m in here
                    if piece.start() <= m.start < piece.end()
                }
                for mark, names in _sentence_ties(piece[0], list(inside)).items():
                    cands[inside[mark]] |= names
        for mark, names in cands.items():
            if len(names) == 1:
                yield mark.fact, next(iter(names))


# --- faithfulness -----------------------------------------------------------


@dataclass(frozen=True)
class Faithfulness:
    ratio: Ratio
    unsupported: tuple[Fact, ...]
    raw_money_leak: bool


def faithfulness_proxy(raw_answer: str, context: Iterable[Any]) -> Faithfulness:
    """Supported facts / facts in `raw_answer`. An invalid date is never
    supported, whatever the context says. A day and month with no year is
    supported by a context date with that day and month in any year; a date
    with a year only by that exact date. A month span ("a 6-month extension") is no
    fact, unless a tool result carries `months`: then it must match one of those values,
    or its number is an unsupported count (Q55). When both lists are in the context, a
    count or amount token the answer ties to "deposits" or "securities" must come from
    that list's own results: figures swapped between the lists are unsupported."""
    spans: list[tuple[str, str]] = []
    marks: list[_Mark] = []
    facts, leak = _scan(raw_answer, spans, marks)
    items = list(context)
    known = _context_durations(items)
    by_list = _facts_by_list(items)
    swapped = (
        [f for f, name in _figure_ties(raw_answer, marks) if f not in by_list[name]]
        if by_list
        else []
    )
    clash = tuple(dict.fromkeys([
        *(Fact(FactKind.COUNT, n) for n, unit in spans if unit in known and n not in known[unit]),
        *swapped,
    ]))
    unique = tuple(dict.fromkeys([*facts, *clash]))
    ctx = context_facts(items)
    unsupported = tuple(
        f for f in unique if f.value.startswith(_INVALID) or f not in ctx or f in clash
    )
    return Faithfulness(Ratio(len(unique) - len(unsupported), len(unique)), unsupported, leak)


# --- retrieval --------------------------------------------------------------


def context_precision_proxy(retrieved: Iterable[str], expected: Iterable[str]) -> Ratio:
    """|R & G| / |R| over sets. Empty R: 1/1 when G is empty too, else 0/1."""
    got, want = set(retrieved), set(expected)
    if not got:
        return Ratio(0, 1) if want else Ratio(1, 1)
    return Ratio(len(got & want), len(got))


def context_recall(retrieved: Iterable[str], expected: Iterable[str]) -> Ratio:
    """|R & G| / |G|; empty G is vacuously 1/1."""
    got, want = set(retrieved), set(expected)
    if not want:
        return Ratio(1, 1)
    return Ratio(len(got & want), len(want))


def average_precision_at_k(ranked: Sequence[str], relevant: Iterable[str], k: int) -> Decimal:
    """(1/min(k,|G|)) * sum P@i * rel(i) over the first k distinct ranked items.
    Empty G -> 1."""
    if k < 1:
        raise ValueError("k must be >= 1")
    want = set(relevant)
    if not want:
        return _q(_ONE)
    hits = 0
    total = Decimal(0)
    for i, item in enumerate(list(dict.fromkeys(ranked))[:k], start=1):
        if item in want:
            hits += 1
            total += Decimal(hits) / Decimal(i)
    return _q(total / Decimal(min(k, len(want))))


# --- trace helpers ----------------------------------------------------------


def query_securities_ref_ids(events: Iterable[TraceEvent]) -> tuple[str, ...]:
    """Reference ids every `query_securities` observation returned, in order, unique."""
    out: list[str] = []
    for e in events:
        if e.kind is TraceKind.OBSERVATION and e.tool == "query_securities" and e.payload:
            # One list's result is flat; both lists come back each under its own key.
            results = (e.payload, e.payload.get("security_list"), e.payload.get("deposit_list"))
            for result in results:
                ids = result.get("ref_ids") if isinstance(result, Mapping) else None
                if isinstance(ids, list):
                    out.extend(i for i in ids if isinstance(i, str))
    return tuple(dict.fromkeys(out))


def raw_answer(completions: Sequence[Completion]) -> str | None:
    """The model's final text: the last completion, when it asked for no tool."""
    if not completions:
        return None
    last = completions[-1]
    return last.content if last.content and not last.tool_calls else None


def turn_context(events: Iterable[TraceEvent]) -> tuple[Mapping[str, Any], ...]:
    """This turn's OBSERVATION and PROPOSAL payloads (R3). A result whose call named one list
    is put under that list's key, the shape a call that names no list already returns."""
    out: list[Mapping[str, Any]] = []
    named: str | None = None
    for e in events:
        if e.kind is TraceKind.ACTION:
            calls = tool_calls([e])
            asked = calls[0].args.get("list") if calls else None
            named = asked if asked in _LISTS else None
        elif e.kind in (TraceKind.OBSERVATION, TraceKind.PROPOSAL):
            if e.payload is not None:
                nest = (
                    named is not None
                    and e.payload.get("list") not in _LISTS  # it says so itself
                    and not any(name in e.payload for name in _LISTS)
                )
                out.append({str(named): e.payload} if nest else e.payload)
            named = None
    return tuple(out)


@dataclass(frozen=True)
class ToolCallView:
    name: str
    args: Mapping[str, Any]


def tool_calls(events: Iterable[TraceEvent]) -> tuple[ToolCallView, ...]:
    """ACTION events as (tool, parsed arguments); bad JSON or a non-object -> {}."""
    out: list[ToolCallView] = []
    for e in events:
        if e.kind is not TraceKind.ACTION or e.tool is None:
            continue
        try:
            args = json.loads(e.text)
        except ValueError:
            args = {}
        out.append(ToolCallView(e.tool, args if isinstance(args, dict) else {}))
    return tuple(out)


# --- trace relevancy --------------------------------------------------------

ENTITY_ARG_KEYS = ("borrower_group", "depositor_group", "borrower_name", "depositor_name", "ref_id")
PERIOD_ARG_KEYS = ("months", "due_period", "period", "new_due_date")
_RESOLVE_TOOL = "resolve_entity"


@dataclass(frozen=True)
class Focus:
    """What the user asked about. `ambiguous` non-empty means the right move
    was to ask, so any entity argument in a non-resolve call is wrong (R5)."""

    entity: str | None
    ambiguous: tuple[str, ...] = ()
    metric: str | None = None
    metric_args: Mapping[str, Any] = field(default_factory=dict)
    period: bool = False


@dataclass(frozen=True)
class TraceRelevancy:
    entity_match: bool
    wrong_entity: bool
    metric_match: bool
    period_match: bool
    capability_gap: bool


def _norm(value: Any) -> str | None:
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def trace_relevancy_proxy(
    calls: Sequence[ToolCallView],
    focus: Focus,
    *,
    faithfulness: Faithfulness | None = None,
) -> TraceRelevancy:
    """`capability_gap`: the asked metric was never called AND the answer
    stated facts no tool supplied (or faithfulness was not given)."""
    used = [
        (c.name, n) for c in calls for k in ENTITY_ARG_KEYS if (n := _norm(c.args.get(k)))
    ]
    acted_on = [n for name, n in used if name != _RESOLVE_TOOL]
    target = _norm(focus.entity)
    entity_match = target is None or any(n == target for _, n in used)
    if focus.ambiguous:
        wrong_entity = bool(acted_on)
    else:
        wrong_entity = target is not None and any(n != target for n in acted_on)
    metric_match = focus.metric is None or any(
        c.name == focus.metric and all(c.args.get(k) == v for k, v in focus.metric_args.items())
        for c in calls
    )
    period_match = not focus.period or any(
        c.args.get(k) not in (None, "") for c in calls for k in PERIOD_ARG_KEYS
    )
    capability_gap = not metric_match and (faithfulness is None or bool(faithfulness.unsupported))
    return TraceRelevancy(entity_match, wrong_entity, metric_match, period_match, capability_gap)


# --- production -------------------------------------------------------------


def production_scores(
    events: Sequence[TraceEvent], completions: Sequence[Completion]
) -> dict[str, Any] | None:
    """The `agent_turns.eval_scores` payload; None when the turn has no raw
    answer. No floats; `unsupported_kinds` are kind names only (R8)."""
    answer = raw_answer(completions)
    if answer is None:
        return None
    f = faithfulness_proxy(answer, turn_context(events))
    return {
        "grounding_version": GROUNDING_VERSION,
        "faithfulness_proxy": f.ratio.text,
        "facts_total": f.ratio.total,
        "facts_unsupported": len(f.unsupported),
        "unsupported_kinds": sorted({u.kind.value for u in f.unsupported}),
        "raw_money_leak": f.raw_money_leak,
        "context_precision_proxy": None,
        "trace_relevancy_proxy": None,
    }
