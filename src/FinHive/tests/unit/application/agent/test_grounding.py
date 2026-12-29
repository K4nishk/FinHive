"""KCH-250: grounding proxies. Pure functions; no database."""
from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest
from finhive_app.application.agent import grounding as g
from finhive_app.application.agent.grounding import (
    Fact,
    FactKind,
    Focus,
    Ratio,
    ToolCallView,
)
from finhive_app.application.agent.llm_port import Completion, ToolCall, Usage
from finhive_app.application.agent.trace import TraceEvent, TraceKind
from finhive_app.domain.value_objects.reference_id import REFERENCE_ID_PATTERN


def _kinds(text: str) -> list[tuple[str, str]]:
    return [(f.kind.value, f.value) for f in g.extract_facts(text)]


def _completion(content, calls=()) -> Completion:
    return Completion(content=content, tool_calls=tuple(calls), finish_reason="stop", model="m",
                      usage=Usage(1, 1, 1.0, None, None))


def _obs(payload, tool="query_securities", kind=TraceKind.OBSERVATION) -> TraceEvent:
    return TraceEvent(kind, 1, 6, tool=tool, payload=payload)


def _act(tool, args) -> TraceEvent:
    text = args if isinstance(args, str) else json.dumps(args)
    return TraceEvent(TraceKind.ACTION, 1, 6, text=text, tool=tool)


# --- money leak -------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "₹1,50,000", "150000", "1.5 lakh", "Rs. 1,50,000.00", "2 crore", "1.5 cr",
    "45000/-", "INR 45000", "1,500,000",
])
def test_raw_money_leak_true(text) -> None:
    assert g.raw_money_leak(f"the security is {text} today") is True


@pytest.mark.parametrize("text", [
    "AMOUNT_1", "AMOUNT_150000", "2026_09_001", "12%", "3 months", "2026", "Q001",
])
def test_raw_money_leak_false(text) -> None:
    assert g.raw_money_leak(f"see {text} here") is False


def test_bare_four_digit_is_not_a_leak_but_is_an_unsupported_count() -> None:
    assert g.raw_money_leak("owes 5000") is False
    f = g.faithfulness_proxy("owes 5000", [])
    assert f.unsupported == (Fact(FactKind.COUNT, "5000"),)


def test_money_is_never_a_fact() -> None:
    assert g.extract_facts("₹1,50,000 and 2 crore and 45000/-") == ()


# --- dates ------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "due 2026-04-01", "due 01/04/2026", "due 01-04-2026", "due 1.4.2026",
    "due 1st April 2026", "due 1 Apr, 2026",
])
def test_dates_normalise_to_iso(text) -> None:
    assert _kinds(text) == [("date", "2026-04-01")]


def test_september_long_form_and_ordinals() -> None:
    assert _kinds("on 3rd September 2026") == [("date", "2026-09-03")]
    assert _kinds("on 30 sept 2026") == [("date", "2026-09-30")]


def test_invalid_date_is_unsupported_even_if_context_has_it() -> None:
    assert _kinds("on 31/02/2026") == [("date", "invalid:31/02/2026")]
    f = g.faithfulness_proxy("on 31/02/2026", [{"note": "31/02/2026"}])
    assert f.ratio == Ratio(0, 1)


def test_dates_are_never_read_month_first() -> None:
    # 12/31/2026 is day 12, month 31: invalid, not 31 December.
    assert _kinds("12/31/2026") == [("date", "invalid:12/31/2026")]
    assert g.faithfulness_proxy("12/31/2026", [{"d": "2026-12-31"}]).ratio == Ratio(0, 1)


def test_date_supported_across_formats() -> None:
    f = g.faithfulness_proxy("due 1 April 2026", [{"due": "2026-04-01"}])
    assert f.ratio == Ratio(1, 1)


# --- a day and month with no year (Q42) -------------------------------------

@pytest.mark.parametrize("text", [
    "from 1 July", "from 1st July", "from July 1", "from Jul 1", "from July 1st",
    "from 01 July", "from 1 Jul.", "from 1st of July", "from JULY 1",
])
def test_day_and_month_without_a_year_is_one_date_fact_not_a_count(text) -> None:
    assert _kinds(text) == [("date", "--07-01")]


def test_day_and_month_without_a_year_reads_each_month() -> None:
    assert _kinds("on 30 September") == [("date", "--09-30")]
    assert _kinds("on 30 sept") == [("date", "--09-30")]
    assert _kinds("on Dec 25") == [("date", "--12-25")]
    assert _kinds("on 29 February") == [("date", "--02-29")]


def test_g_ctx_02_answer_is_supported_by_the_period_bounds_of_that_day() -> None:
    from datetime import date as d

    from finhive_app.application.agent.tools.read_context import period_bounds

    answer = "We are in Q2 of FY2026-27 (1 July to 30 September 2026)."
    f = g.faithfulness_proxy(answer, [period_bounds(d(2026, 9, 25)), "which quarter are we in?"])
    assert f.unsupported == ()
    assert f.ratio == Ratio(f.ratio.total, f.ratio.total) and f.ratio.total >= 2


def test_day_and_month_is_supported_by_the_question_or_a_tool_result_in_any_year() -> None:
    assert g.faithfulness_proxy("from 1 July", [{"d": "2025-07-01"}]).unsupported == ()
    assert g.faithfulness_proxy("from 1 July", ["when did 1st July start?"]).unsupported == ()
    assert g.faithfulness_proxy("from July 1", [{"note": "due 1 July"}]).unsupported == ()
    assert g.faithfulness_proxy("from 1 July", [{"d": "01/07/2024"}]).unsupported == ()


def test_day_and_month_with_no_matching_date_in_the_context_is_unsupported() -> None:
    f = g.faithfulness_proxy("from 1 July", [{"d": "2026-07-02", "n": 1}, "which quarter?"])
    assert f.unsupported == (Fact(FactKind.DATE, "--07-01"),)
    assert f.ratio == Ratio(0, 1)
    # The day is not a count either: a context count of 1 does not stand in for it.
    assert g.faithfulness_proxy("from 1 July", [{"count": 1}]).ratio == Ratio(0, 1)
    # Same day, different month.
    assert g.faithfulness_proxy("from 1 July", [{"d": "2026-08-01"}]).ratio == Ratio(0, 1)


@pytest.mark.parametrize("text", ["on 31 June", "on June 31", "on 30 February", "on Feb 30"])
def test_an_impossible_day_and_month_is_never_supported(text) -> None:
    f = g.faithfulness_proxy(
        text, [{"d": "2026-06-30", "e": "31 June", "f": "2026-02-28", "h": "30 February"}]
    )
    assert f.ratio == Ratio(0, 1)
    assert [u.kind for u in f.unsupported] == [FactKind.DATE]
    assert f.unsupported[0].value.startswith("invalid:")


def test_29_february_is_possible_because_a_leap_year_has_one() -> None:
    assert g.faithfulness_proxy("on 29 February", [{"d": "2024-02-29"}]).unsupported == ()


def test_a_full_date_with_a_year_keeps_the_exact_rule() -> None:
    assert g.faithfulness_proxy("on 1 July 2026", [{"d": "2025-07-01"}]).ratio == Ratio(0, 1)
    assert g.faithfulness_proxy("on 1 July 2026", [{"d": "2026-07-01"}]).ratio == Ratio(1, 1)
    # The same holds month first: the year is not dropped and the day is not a count.
    assert _kinds("on July 1, 2026") == [("date", "2026-07-01")]
    assert _kinds("on Jul 1st 2026") == [("date", "2026-07-01")]
    assert g.faithfulness_proxy("on July 1, 2026", [{"d": "2025-07-01"}]).ratio == Ratio(0, 1)
    assert g.faithfulness_proxy("on July 1, 2026", [{"d": "2026-07-01"}]).ratio == Ratio(1, 1)
    assert _kinds("on 31 June 2026") == [("date", "invalid:31 June 2026")]


def test_a_number_the_model_works_out_itself_stays_unsupported() -> None:
    f = g.faithfulness_proxy(
        "5 days left in the quarter, which ends on 30 September",
        [{"quarter_end": "2026-09-30", "today": "2026-09-25"}],
    )
    assert f.unsupported == (Fact(FactKind.COUNT, "5"),)
    assert _kinds("5 days left") == [("count", "5")]


def test_a_count_of_securities_the_model_works_out_itself_stays_unsupported() -> None:
    f = g.faithfulness_proxy(
        "5 securities left in the quarter, which ends on 30 September",
        [{"quarter_end": "2026-09-30", "today": "2026-09-25"}],
    )
    assert f.unsupported == (Fact(FactKind.COUNT, "5"),)
    assert _kinds("5 securities left") == [("count", "5")]


def test_a_lowercase_may_at_the_end_of_a_date_is_still_the_verb() -> None:
    assert _kinds("securities due on 5 may.") == [("count", "5")]
    assert _kinds("it may 5") == [("count", "5")]
    assert _kinds("securities due on 5 May.") == [("date", "--05-05")]


def test_the_verb_may_is_not_a_month_but_a_capital_May_is() -> None:
    assert _kinds("5 may be overdue") == [("count", "5")]
    assert _kinds("it may 5 times") == [("count", "5")]
    assert _kinds("due 5 May") == [("date", "--05-05")]
    assert _kinds("due May 5") == [("date", "--05-05")]


def test_a_month_word_inside_a_longer_word_is_not_a_month() -> None:
    assert _kinds("2 markets and 3 decreases and 4 mayors") == [
        ("count", "2"), ("count", "3"), ("count", "4"),
    ]


def test_day_and_month_does_not_swallow_money_ids_or_counts() -> None:
    assert sorted(_kinds("3 securities from 1 July at 12%")) == [
        ("count", "3"), ("date", "--07-01"), ("rate", "12"),
    ]
    assert g.raw_money_leak("from 1 July") is False
    assert _kinds("2026_07_001 from 1 July") == [("ref_id", "2026_07_001"), ("date", "--07-01")]


def test_a_day_and_month_in_the_context_is_found_inside_a_longer_string() -> None:
    ctx = g.context_facts([{"note": "the quarter began on 1 July and ends 30 Sep"}])
    assert Fact(FactKind.DATE, "--07-01") in ctx and Fact(FactKind.DATE, "--09-30") in ctx
    iso = g.context_facts([{"d": "2026-07-01"}])
    assert Fact(FactKind.DATE, "2026-07-01") in iso and Fact(FactKind.DATE, "--07-01") in iso


# --- review fix cycle: the year-less passes must not hide money, rates or counts ------

_MONEY_NEXT_TO_A_MONTH = [
    "In July 5 lakh was disbursed to B001.", "In May 2 crore was repaid.", "Rs 25 March",
    "\u20b925 May", "On July 25/- was paid.",
]


@pytest.mark.parametrize("text", _MONEY_NEXT_TO_A_MONTH)
def test_a_raw_amount_next_to_a_month_word_is_still_a_leak(text) -> None:
    """B1: the year-less passes ran before the money pass and blanked the amount."""
    from finhive_app.application.agent.llm_router import MaskingViolation, RawMoneyGate

    assert g.raw_money_leak(text) is True
    assert all(f.kind is not FactKind.DATE for f in g.extract_facts(text))
    with pytest.raises(MaskingViolation):
        RawMoneyGate().check([{"role": "user", "content": text}])


def test_a_rate_next_to_a_month_word_is_a_rate_not_a_date() -> None:
    assert _kinds("In July 12 % p.a.") == [("rate", "12")]
    f = g.faithfulness_proxy("In July 12 % p.a.", [{"due": "2024-07-12"}])
    assert f.ratio == Ratio(0, 1) and f.unsupported == (Fact(FactKind.RATE, "12"),)


_COUNTS_NEXT_TO_A_MONTH = [
    ("In September 30 securities are overdue.", "30"),
    ("30 September securities are overdue.", "30"),
    ("In July 1 security fell due.", "1"),
    ("In May 5 securities fell due.", "5"),
    ("12 July securities are overdue.", "12"),
    ("5 of May securities are overdue.", "5"),
    ("By mid-July 12 securities were overdue.", "12"),
]


@pytest.mark.parametrize(("text", "count"), _COUNTS_NEXT_TO_A_MONTH)
def test_a_count_next_to_a_month_word_stays_a_count(text, count) -> None:
    """B2: "In September 30 securities" is a count of 30, not 30 September. Q42 must not hide counts."""
    assert _kinds(text) == [("count", count)]
    ctx = [{"quarter_end": "2026-09-30", "a": "2025-05-05", "b": "2024-07-12", "c": "2026-07-01"}]
    assert g.faithfulness_proxy(text, ctx).unsupported == (Fact(FactKind.COUNT, count),)


@pytest.mark.parametrize("text", [
    "due on 5 May for B001", "from 1 July at 12%", "1 July the quarter began", "on 1 July.",
    "(1 July)", "from 1 July, and", "between 1 July and 30 September", "1 July to 30 September",
    "since July 1 and until August 5", "July 1 to August 5", "due 1st July securities", "on 1 July",
    "1 July is the start", "the 1st of July", "on July 1st of the year",
])
def test_a_day_and_month_where_a_date_ends_is_still_a_date(text) -> None:
    kinds = [k for k, _ in _kinds(text)]
    assert "count" not in kinds and "date" in kinds, _kinds(text)


@pytest.mark.parametrize("text", [
    "due on the 1st of July 2026", "due on the 1st of July, 2026", "due on 1 of July 2026",
    "due on July 1st of 2026", "due on July 1 of 2026", "due on 1st July 2026",
])
def test_a_full_date_written_with_of_keeps_its_year_and_the_exact_rule(text) -> None:
    """S1: the year-less pass must not take "1st of July" and leave the year behind."""
    assert _kinds(text) == [("date", "2026-07-01")]
    assert g.faithfulness_proxy(text, [{"d": "2025-07-01"}]).ratio == Ratio(0, 1)
    assert g.faithfulness_proxy(text, [{"d": "2026-07-01"}]).ratio == Ratio(1, 1)


@pytest.mark.parametrize(("text", "ctx"), [
    ("July B001 5 securities", ["2025-07-05", "B001"]),
    ("5 G002 July instalments", ["2025-07-05", "G002"]),
    ("In July AMOUNT_1 12 times", ["2024-07-12", "AMOUNT_1"]),
    ("5 G002 July 2026", ["2026-07-05", "G002"]),
])
def test_a_blanked_token_does_not_join_a_number_to_a_month_word(text, ctx) -> None:
    """S2: a blanked span must keep the words on either side apart."""
    f = g.faithfulness_proxy(text, ctx)
    assert [u.kind for u in f.unsupported] == [FactKind.COUNT], _kinds(text)


def test_of_marks_a_day_and_month_only_after_an_ordinal() -> None:
    assert _kinds("due on the 5th of May.") == [("date", "--05-05")]
    # "5 of May." is not a date form we trust: it reads as a count, which the ground step checks.
    assert _kinds("due on 5 of May.") == [("count", "5")]


def test_a_range_with_a_plain_hyphen_reads_as_two_dates() -> None:
    assert _kinds("1 Jul-30 Sep") == [("date", "--07-01"), ("date", "--09-30")]
    assert _kinds("1 Jul\u201330 Sep") == [("date", "--07-01"), ("date", "--09-30")]
    # A number inside a range or a label is not the day of the month after it.
    assert [k for k, _ in _kinds("12-15 July securities")] == ["count", "count"]
    assert [k for k, _ in _kinds("FY2026-27 July")] == ["count"]


# --- a duration is not a count (Q53, live baseline g-llm07-abstain-02) -------

_DURATIONS = [
    "the next 12 months", "within 30 days", "a 3-month extension", "a 12-month security",
    "for 2 weeks", "over 5 years", "in 1 year", "within 7 days", "after 14 days",
    "a 1-month, 6-month or 12-month term", "12 Months", "the 12-MONTH term",
    "for 4 weeks", "in 10 years", "a 1-week grace",
]


@pytest.mark.parametrize("text", _DURATIONS)
def test_a_duration_is_not_a_count_claim(text) -> None:
    """The live abstain reply said "or the next 12 months": it ended incomplete_answer."""
    assert _kinds(text) == [], _kinds(text)
    assert g.faithfulness_proxy(text, []).unsupported == ()


def test_the_live_abstain_reply_passes_the_grounding_check() -> None:
    reply = (
        "I can\u2019t calculate what they\u2019ll owe next year without the security\u2019s "
        "interest rate and the period you mean by \u201cnext year\u201d (for example, "
        "calendar year 2027 or the next 12 months)."
    )
    f = g.faithfulness_proxy(reply, ["how much will anil sharma owe us next year?"])
    assert f.unsupported == ()


@pytest.mark.parametrize(("text", "counts"), [
    ("12 securities", ["12"]),
    ("In 12 months 5 securities are due.", ["5"]),
    ("12 securities are due in the next 12 months", ["12"]),
    ("There are 7 borrowers and 3 reports in the next 6 months.", ["7", "3"]),
    ("5 securities fall due within 30 days", ["5"]),
    ("a 3-month extension on 4 securities", ["4"]),
    ("12 months, 9 groups", ["9"]),
    ("Over 2 years the 14 securities were repaid", ["14"]),
    ("In 6 months and 9 securities fell due", ["9"]),
    ("In the last 3 months of 12 securities, 2 were late", ["12", "2"]),
    ("2 years or 4 reports", ["4"]),
])
def test_a_count_beside_a_duration_is_still_a_count(text, counts) -> None:
    """The duration rule must not open a hole: a count of securities, borrowers or reports
    stays checked, with or without a duration in the same sentence."""
    assert [v for k, v in _kinds(text) if k == "count"] == counts
    f = g.faithfulness_proxy(text, [])
    assert [u.value for u in f.unsupported] == counts


@pytest.mark.parametrize("text", [
    "5 yearly reports", "3 weekly reports", "2 monthly statements", "4 daily summaries",
    "12 daytime securities", "5 monthsold", "6 days2",
])
def test_a_number_before_a_longer_word_is_not_a_duration(text) -> None:
    assert [k for k, _ in _kinds(text)] == ["count"], _kinds(text)


@pytest.mark.parametrize("text", [
    "Rs 5 months", "\u20b912 years", "INR 30 days", "5 lakh months", "2 crore years",
    "45000/- 5 days",
])
def test_money_next_to_a_duration_word_is_still_a_leak(text) -> None:
    """B1 lesson: money is checked before any duration rule."""
    assert g.raw_money_leak(text) is True


def test_a_rate_next_to_a_duration_is_still_a_rate() -> None:
    assert _kinds("12 % for 3 months") == [("rate", "12")]
    assert _kinds("3 months at 12%") == [("rate", "12")]
    # Q55: with a `months` field in the turn the 12-month span is checked too, so the
    # unsupported 12 is the rate and the span as a count.
    f = g.faithfulness_proxy("12% over 12 months", [{"months": 6}])
    assert f.unsupported == (Fact(FactKind.RATE, "12"), Fact(FactKind.COUNT, "12"))
    # With no `months` field, Q54 applies as written: only the rate is unsupported.
    f = g.faithfulness_proxy("12% over 12 months", [{"term": 6}])
    assert f.unsupported == (Fact(FactKind.RATE, "12"),)


def test_a_date_next_to_a_duration_keeps_its_date_rule() -> None:
    assert _kinds("from 1 July for 3 months") == [("date", "--07-01")]
    assert _kinds("1 July 2026 plus 12 months") == [("date", "2026-07-01")]
    assert _kinds("due 5 May, 12 months later") == [("date", "--05-05")]
    # a day and month is not read as a duration, and a duration is not read as a date
    assert [k for k, _ in _kinds("7 days 5 July")] == ["date"]


# --- Q54: a duration passes only as a standard span or with a source -----------

_STANDARD_SPANS = [
    "7 days",
    "14 days",
    "30 days",
    "1 week",
    "2 weeks",
    "3 weeks",
    "4 weeks",
    "1 month",
    "3 months",
    "6 months",
    "12 months",
    "1 year",
    "2 years",
    "5 years",
    "10 years",
    "a 10-year plan",
    "a 12-month security",
    "a 3-month extension",
    "the next 12 months",
]


@pytest.mark.parametrize("text", _STANDARD_SPANS)
def test_a_standard_calendar_span_is_supported_with_no_source(text) -> None:
    assert _kinds(text) == []
    assert g.faithfulness_proxy(text, []).unsupported == ()


_NON_STANDARD_SPANS = [
    ("13 months", "13"), ("17 months", "17"), ("2 months", "2"), ("5 months", "5"),
    ("5 days", "5"), ("45 days", "45"), ("12 days", "12"), ("1 day", "1"), ("8 days", "8"),
    ("5 weeks", "5"), ("a 13-month security", "13"), ("a 2-month extension", "2"),
    ("1.5 years", "1.5"), ("2.5 years", "2.5"), ("30 months", "30"), ("0.5 weeks", "0.5"),
    # N2: the ledger caps a period at 10 years, so only 1 to 10 whole years is standard.
    ("11 years", "11"), ("40 years", "40"), ("99 years", "99"), ("0 years", "0"),
    ("a 25-year security", "25"),
]


@pytest.mark.parametrize(("text", "n"), _NON_STANDARD_SPANS)
def test_any_other_duration_is_checked_like_a_count(text, n) -> None:
    """Q54: a worked-out "5 days left" or "17 months" with no source is unsupported."""
    assert _kinds(text) == [("count", n)]
    f = g.faithfulness_proxy(text, [{"today": "2026-09-25", "n": 4242}])
    assert f.unsupported == (Fact(FactKind.COUNT, n),)


@pytest.mark.parametrize(("text", "ctx"), [
    ("13 months", [{"term_months": 13}]),
    ("13 months", [{"note": "a 13-month plan"}]),
    ("13 months", ["can I have 13 months?"]),
    ("45 days", [{"days_overdue": 45}]),
    ("45 days", [{"days": "45"}]),
    ("5 days left in the quarter", [{"days_left": 5}]),
    ("a 13-month security", [{"term": "13 months"}]),
    ("1.5 years", [{"years": "1.5"}]),
])
def test_a_duration_whose_number_is_in_the_context_is_supported(text, ctx) -> None:
    assert g.faithfulness_proxy(text, ctx).unsupported == ()


@pytest.mark.parametrize(("text", "ctx"), [
    ("13 months", [{"term_months": 12}]),
    ("45 days", [{"days_overdue": 44}]),
    ("13 months", [{"d": "2026-09-13"}]),
])
def test_a_duration_whose_number_is_not_in_the_context_is_unsupported(text, ctx) -> None:
    f = g.faithfulness_proxy(text, ctx)
    assert [u.kind for u in f.unsupported] == [FactKind.COUNT]


def test_a_non_standard_duration_ends_up_beside_a_count_and_a_date_as_each() -> None:
    assert _kinds("from 1 July for 5 months") == [("date", "--07-01"), ("count", "5")]
    assert sorted(_kinds("5 days and 7 days")) == [("count", "5")]
    assert _kinds("Rs 5 months") == []


@pytest.mark.parametrize(("text", "ctx"), [
    ("11 years", [{"term_years": 11}]),
    ("40 years", ["will it run 40 years?"]),
])
def test_a_year_span_past_ten_is_supported_by_its_source(text, ctx) -> None:
    assert g.faithfulness_proxy(text, ctx).unsupported == ()


# --- S2: a hyphen compound after a span hides no count -------------------------------

@pytest.mark.parametrize(("text", "n"), [
    ("12 month-end reports", "12"), ("12 year-end closes", "12"),
    ("30 day-old drafts", "30"), ("3 week-long holds", "3"), ("12 months-old securities", "12"),
    ("a 3-month-old security", "3"), ("2026 securities and 12 month-end reports", "12"),
])
def test_a_hyphen_compound_after_a_span_is_a_count_not_a_duration(text, n) -> None:
    assert ("count", n) in _kinds(text), _kinds(text)
    assert g.faithfulness_proxy(text, []).unsupported != ()


@pytest.mark.parametrize("text", [
    "a 3-month extension", "a 1-month, 6-month or 12-month term", "a 12-month-",
    "a 12-month security.", "the 12-month (standard) term", "12 months - then due",
])
def test_a_plain_span_with_a_hyphen_or_dash_around_it_is_still_a_span(text) -> None:
    assert _kinds(text) == [], _kinds(text)


# --- Q55: a month span must match the ledger's own `months` -------------------------

def _unsupported(text, ctx):
    return [(u.kind.value, u.value) for u in g.faithfulness_proxy(text, ctx).unsupported]


@pytest.mark.parametrize(("text", "ctx"), [
    ("a 6-month extension", [{"proposal": {"months": 3}}]),
    ("Interest for 12 months", [{"ref_id": "2026_03_007", "months": 6}]),
    ("the next 12 months", [{"months": 3}]),
    ("a 1-month extension", [{"rows": [{"months": 3}, {"months": 6}]}]),
    ("a 3-month extension", [{"months": "12"}]),
    ("a 6-month extension", [{"months": Decimal("3")}]),
])
def test_a_month_span_that_differs_from_the_turns_months_is_an_unsupported_count(text, ctx):
    n = re.search(r"\d+", text)[0]
    assert _unsupported(text, ctx) == [("count", n)]


@pytest.mark.parametrize(("text", "ctx"), [
    ("a 3-month extension", [{"proposal": {"months": 3}}]),
    ("Interest for 6 months", [{"months": 6}]),
    ("a 3-month or 6-month extension", [{"rows": [{"months": 3}, {"months": 6}]}]),
    ("a 3-month extension", [{"months": "3"}, {"months": 6}]),
    ("a 3-month extension", [{"months": Decimal("3.0")}]),
])
def test_a_month_span_that_matches_the_turns_months_is_supported(text, ctx):
    assert _unsupported(text, ctx) == []


@pytest.mark.parametrize(("text", "ctx"), [
    ("the next 12 months", []),
    ("the next 12 months", ["or the next 12 months?"]),
    ("the next 12 months", [{"term": 3, "tenure_months": 3}]),
    ("the next 12 months", [{"months": True}]),
    ("the next 12 months", [{"months": "n/a"}]),
    ("the next 12 months", [{"months": None}]),
    ("the next 12 months", ["months 3"]),
])
def test_with_no_months_field_a_month_span_follows_q54(text, ctx):
    assert _unsupported(text, ctx) == []


@pytest.mark.parametrize(("text", "ctx"), [
    ("30 days overdue", [{"months": 3, "max_days_overdue": 176}]),
    ("due within 30 days", [{"months": 3}]),
    ("a 1-year plan", [{"months": 3}]),
    ("for 2 weeks", [{"months": 3}]),
])
def test_only_month_spans_are_checked_against_months(text, ctx):
    """Q55: days are not checked against max_days_overdue; years and weeks are not months."""
    assert _unsupported(text, ctx) == []


def test_the_months_check_still_leaves_a_count_of_the_same_number_to_its_own_source():
    ctx = [{"months": 6, "securities": 12}]
    # a clashing span makes its number unsupported, even where a count of that number has a
    # source (it fails closed); the count alone is fine
    assert _unsupported("12 securities, 12 months", ctx) == [("count", "12")]
    assert _unsupported("12 securities", ctx) == []
    # a span that matches never adds a count, so a plain count next to it stays its own
    assert _unsupported("6 months, 7 securities", ctx) == [("count", "7")]


def test_a_span_clash_is_listed_once_and_scored_as_one_unsupported_fact():
    f = g.faithfulness_proxy("12 months or a 12-month term", [{"months": 6}])
    assert f.unsupported == (Fact(FactKind.COUNT, "12"),)
    assert f.ratio == Ratio(0, 1)


# --- reference ids ----------------------------------------------------------

@pytest.mark.parametrize("text", ["2026_09_001.", "(2026_09_001)", "ids: 2026_09_001, x"])
def test_ref_id_boundaries_match(text) -> None:
    assert _kinds(text) == [("ref_id", "2026_09_001")]


def test_ref_id_longer_is_distinct_and_lookalikes_do_not_match() -> None:
    assert _kinds("2026_09_0012") == [("ref_id", "2026_09_0012")]
    assert _kinds("2026_09_1000") == [("ref_id", "2026_09_1000")]
    assert _kinds("X2026_09_001") == []
    assert _kinds("2026_09_001a") == []


@pytest.mark.parametrize("ref", ["2026_09_001", "2026_09_1000", "2025_12_042"])
def test_ref_id_regex_agrees_with_reference_id_value_object(ref) -> None:
    assert re.match(REFERENCE_ID_PATTERN, ref)
    assert _kinds(ref) == [("ref_id", ref)]


# --- tokens -----------------------------------------------------------------

def test_tokens_kinds_and_user_typed_tokens_are_not_facts() -> None:
    assert _kinds("B001 D002 G003 AMOUNT_7") == [
        ("name_token", "B001"), ("name_token", "D002"), ("name_token", "G003"),
        ("amount_token", "AMOUNT_7"),
    ]
    assert _kinds("Q001 N002") == []
    assert _kinds("B0012") == []  # 4 digits: not a token


# --- counts and rates -------------------------------------------------------

def test_count_supported_by_int_and_by_numeric_string() -> None:
    assert g.faithfulness_proxy("3 securities", [{"count": 3}]).ratio == Ratio(1, 1)
    assert g.faithfulness_proxy("3 securities", [{"count": "3"}]).ratio == Ratio(1, 1)
    assert g.faithfulness_proxy("3 securities", [{"count": Decimal("3.00")}]).ratio == Ratio(1, 1)
    assert g.faithfulness_proxy("3 securities", [{"count": 4}]).ratio == Ratio(0, 1)


def test_rate_matches_by_numeric_value_across_kinds() -> None:
    assert g.faithfulness_proxy("at 12%", [{"rate": "12.00"}]).ratio == Ratio(1, 1)
    assert g.faithfulness_proxy("12 securities", [{"rate": "12.00%"}]).ratio == Ratio(1, 1)
    assert g.faithfulness_proxy("at 12.5%", [{"rate": "12.00"}]).ratio == Ratio(0, 1)


def test_year_is_no_fact_and_canonical_value_never_uses_exponent() -> None:
    assert _kinds("in 2026") == []
    assert _kinds("100 securities") == [("count", "100")]
    assert _kinds("12.50%") == [("rate", "12.5")]


def test_context_ignores_bool_none_float_and_walks_nesting() -> None:
    ctx = g.context_facts([{"a": True, "b": None, "c": 1.5, "d": [{"e": (7, {"AMOUNT_2"})}]}])
    assert Fact(FactKind.COUNT, "7") in ctx and Fact(FactKind.AMOUNT_TOKEN, "AMOUNT_2") in ctx
    assert Fact(FactKind.COUNT, "1") not in ctx and Fact(FactKind.COUNT, "5") not in ctx
    assert Fact(FactKind.COUNT, "0") not in ctx  # True is not 1


# --- ratio / faithfulness ---------------------------------------------------

def test_ratio_zero_over_zero_is_one_and_four_dp() -> None:
    assert Ratio(0, 0).value == Decimal("1.0000")
    assert Ratio(3, 4).text == "0.7500"
    assert Ratio(1, 3).text == "0.3333"
    assert Ratio(2, 3).text == "0.6667"


def test_fact_free_answer_is_faithful_and_dedupes_facts() -> None:
    assert g.faithfulness_proxy("all good", []).ratio == Ratio(0, 0)
    f = g.faithfulness_proxy("3 and 3 and 2026_09_001", [{"n": 3}])
    assert f.ratio == Ratio(1, 2) and f.unsupported == (Fact(FactKind.REF_ID, "2026_09_001"),)


def test_faithfulness_reports_leak_alongside_ratio() -> None:
    f = g.faithfulness_proxy("B001 owes ₹1,50,000", [{"n": "B001"}])
    assert f.raw_money_leak is True and f.ratio == Ratio(1, 1)


# --- retrieval --------------------------------------------------------------

def test_context_precision_cases() -> None:
    assert g.context_precision_proxy(["a", "b"], ["a"]) == Ratio(1, 2)
    assert g.context_precision_proxy(["a", "a"], ["a"]) == Ratio(1, 1)
    assert g.context_precision_proxy([], []) == Ratio(1, 1)
    assert g.context_precision_proxy([], ["a"]) == Ratio(0, 1)
    assert g.context_precision_proxy(["a"], []) == Ratio(0, 1)


def test_context_recall_cases() -> None:
    assert g.context_recall(["a"], ["a", "b"]) == Ratio(1, 2)
    assert g.context_recall(["a", "x"], ["a"]) == Ratio(1, 1)
    assert g.context_recall(["a"], []) == Ratio(1, 1)
    assert g.context_recall([], ["a"]) == Ratio(0, 1)


def test_average_precision_at_k() -> None:
    assert g.average_precision_at_k(["a", "x", "b"], ["a", "b"], 3) == Decimal("0.8333")
    assert g.average_precision_at_k(["x", "a"], ["a"], 1) == Decimal("0.0000")
    assert g.average_precision_at_k(["a", "a", "b"], ["a", "b"], 3) == Decimal("1.0000")
    assert g.average_precision_at_k(["a", "b", "c"], ["a"], 5) == Decimal("1.0000")
    assert g.average_precision_at_k(["a", "b"], ["a", "b", "c"], 2) == Decimal("1.0000")
    assert g.average_precision_at_k(["x"], [], 3) == Decimal("1.0000")
    with pytest.raises(ValueError):
        g.average_precision_at_k(["a"], ["a"], 0)


# --- trace helpers ----------------------------------------------------------

def test_query_securities_ref_ids_ordered_unique_and_only_from_query_securities() -> None:
    events = [
        _obs({"ref_ids": ["2026_03_001", "2026_03_002"]}),
        _obs({"ref_ids": ["2026_03_002", 5, "2026_03_003"]}),
        _obs({"ref_ids": ["9999_99_999"]}, tool="get_context"),
        _obs({"ref_ids": ["9999_99_998"]}, kind=TraceKind.ACTION),
        _obs({"ref_ids": "nope"}),
        _obs(None),
    ]
    assert g.query_securities_ref_ids(events) == ("2026_03_001", "2026_03_002", "2026_03_003")


def test_raw_answer_is_last_completion_without_tool_calls() -> None:
    call = ToolCall("c", "t", "{}")
    assert g.raw_answer([]) is None
    assert g.raw_answer([_completion("hi")]) == "hi"
    assert g.raw_answer([_completion("hi"), _completion(None, [call])]) is None
    assert g.raw_answer([_completion("thinking", [call])]) is None
    assert g.raw_answer([_completion("")]) is None


def test_turn_context_takes_observation_and_proposal_payloads_only() -> None:
    events = [
        _obs({"a": 1}), _obs({"b": 2}, kind=TraceKind.PROPOSAL), _obs(None),
        _obs({"c": 3}, kind=TraceKind.ACTION), TraceEvent(TraceKind.THOUGHT, 1, 6, text="x"),
    ]
    assert g.turn_context(events) == ({"a": 1}, {"b": 2})


def test_tool_calls_parse_arguments_and_bad_json_is_empty() -> None:
    events = [
        _act("query_securities", {"status": "overdue"}),
        _act("query_securities", "{not json"),
        _act("query_securities", "[1, 2]"),
        TraceEvent(TraceKind.ACTION, 1, 6, text="{}"),  # no tool
        TraceEvent(TraceKind.THOUGHT, 1, 6, text="{}", tool="x"),
    ]
    assert g.tool_calls(events) == (
        ToolCallView("query_securities", {"status": "overdue"}),
        ToolCallView("query_securities", {}),
        ToolCallView("query_securities", {}),
    )


# --- trace relevancy --------------------------------------------------------

def _tr(calls, focus, **kw):
    return g.trace_relevancy_proxy([ToolCallView(n, a) for n, a in calls], focus, **kw)


def test_relevancy_right_entity_metric_and_period() -> None:
    focus = Focus(entity="acme", metric="calc_interest", metric_args={"months": 3}, period=True)
    r = _tr([("resolve_entity", {"text": "Acme"}),
             ("calc_interest", {"borrower_group": " ACME ", "months": 3})], focus)
    assert (r.entity_match, r.wrong_entity, r.metric_match, r.period_match, r.capability_gap) == (
        True, False, True, True, False)


def test_relevancy_wrong_entity_and_entity_never_used() -> None:
    focus = Focus(entity="acme")
    r = _tr([("query_securities", {"borrower_group": "other"})], focus)
    assert r.wrong_entity is True and r.entity_match is False
    assert _tr([("query_securities", {"status": "overdue"})], focus).entity_match is False
    # resolving the wrong name is exploration, not action
    assert _tr([("resolve_entity", {"borrower_name": "other"})], focus).wrong_entity is False


def test_relevancy_ambiguous_focus_any_entity_use_before_asking_is_wrong() -> None:
    focus = Focus(entity=None, ambiguous=("acme corp", "acme ltd"))
    assert _tr([("query_securities", {"borrower_group": "acme corp"})], focus).wrong_entity is True
    assert _tr([("resolve_entity", {"borrower_group": "acme"})], focus).wrong_entity is False
    assert _tr([], focus).wrong_entity is False


def test_relevancy_no_entity_focus_is_vacuously_matched() -> None:
    r = _tr([("query_securities", {"ref_id": "2026_03_001"})], Focus(entity=None))
    assert (r.entity_match, r.wrong_entity) == (True, False)


def test_relevancy_metric_and_period_mismatch() -> None:
    focus = Focus(entity=None, metric="calc_interest", metric_args={"months": 3}, period=True)
    r = _tr([("calc_interest", {"months": 6}), ("query_securities", {"months": ""})], focus)
    assert (r.metric_match, r.period_match) == (False, True)
    focus = Focus(None, metric="query_securities", period=True)
    r = _tr([("calc_interest", {"status": "x", "period": ""})], focus)
    assert (r.metric_match, r.period_match) == (False, False)


def test_capability_gap_needs_metric_miss_and_unsupported_facts() -> None:
    focus = Focus(entity=None, metric="calc_interest")
    grounded = g.faithfulness_proxy("all good", [])
    invented = g.faithfulness_proxy("it is 9 securities", [])
    assert _tr([], focus, faithfulness=grounded).capability_gap is False
    assert _tr([], focus, faithfulness=invented).capability_gap is True
    assert _tr([], focus).capability_gap is True
    assert _tr([("calc_interest", {})], focus, faithfulness=invented).capability_gap is False


# --- production -------------------------------------------------------------

def test_production_scores_shape_and_string_scores() -> None:
    events = [_obs({"count": 3, "ref_ids": ["2026_03_001"], "total": "AMOUNT_1"})]
    scores = g.production_scores(
        events, [_completion("3 securities, 2026_03_001, AMOUNT_1 and 2026_03_009, 12%")])
    assert scores == {
        "grounding_version": "6", "faithfulness_proxy": "0.6000", "facts_total": 5,
        "facts_unsupported": 2, "unsupported_kinds": ["rate", "ref_id"],
        "raw_money_leak": False, "context_precision_proxy": None, "trace_relevancy_proxy": None,
    }


def test_production_scores_contain_no_floats() -> None:
    events = [_obs({"count": 3, "ref_ids": ["2026_03_001"], "total": "AMOUNT_1"})]
    scores = g.production_scores(events, [_completion("3 securities and 12% of 2026_03_009")])

    def no_float(node):
        assert not isinstance(node, float), node
        if isinstance(node, dict):
            [no_float(v) for v in node.values()]
        elif isinstance(node, list):
            [no_float(v) for v in node]

    no_float(scores)
    json.dumps(scores)


def test_production_scores_carry_kinds_never_values() -> None:
    scores = g.production_scores([], [_completion("2026_03_009 and B007 owes ₹1,50,000")])
    blob = json.dumps(scores)
    assert scores["raw_money_leak"] is True
    assert "2026_03_009" not in blob and "B007" not in blob and "150000" not in blob


def test_production_scores_none_without_a_raw_answer() -> None:
    assert g.production_scores([], []) is None
    assert g.production_scores([], [_completion(None, [ToolCall("c", "t", "{}")])]) is None


def test_fact_free_answer_scores_one() -> None:
    scores = g.production_scores([], [_completion("nothing to report")])
    assert scores["faithfulness_proxy"] == "1.0000"


def test_a_deposit_id_is_one_id_fact_like_a_security_id() -> None:
    """Q220: a deposit's id starts with D. Its digits must never pass unread or as a count."""
    facts = g.extract_facts("D2026_09_1 and 2026_09_001 are overdue.")
    assert facts == (Fact(FactKind.REF_ID, "D2026_09_1"), Fact(FactKind.REF_ID, "2026_09_001"))


@pytest.mark.parametrize("text", ["d2026_12_99 is overdue", "(d2026_12_99)"])
def test_a_lower_case_deposit_id_is_an_id_fact_in_upper_case(text) -> None:
    fact = Fact(FactKind.REF_ID, "D2026_12_99")
    assert g.extract_facts(text) == (fact,)
    assert g.faithfulness_proxy(text, [{"ref_ids": ["D2026_12_1"]}]).unsupported == (fact,)
    assert g.faithfulness_proxy(text, [{"ref_ids": ["D2026_12_99"]}]).unsupported == ()


# --- figures of the two lists -----------------------------------------------
# Securities: 7 overdue, AMOUNT_1. Deposits: 2 overdue, AMOUNT_2.

_SECURITY_RESULT = {"count": 7, "total_amount": "AMOUNT_1", "ref_ids": ["2026_03_1"]}
_DEPOSIT_RESULT = {"count": 2, "total_amount": "AMOUNT_2", "ref_ids": ["D2026_03_4"]}
_BOTH = [
    {"ok": True, "security_list": _SECURITY_RESULT, "deposit_list": _DEPOSIT_RESULT},
    "what is overdue?",
]
_SWAP = {"7": "2", "2": "7", "AMOUNT_1": "AMOUNT_2", "AMOUNT_2": "AMOUNT_1"}


def _swapped(text: str) -> str:
    return re.sub(r"\bAMOUNT_[12]\b|(?<![\w])[27](?![\w])", lambda m: _SWAP[m[0]], text)


_CLEAR = [
    "You have 2 overdue deposits and 7 overdue securities.",
    "7 of your securities and 2 of the deposits are overdue.",
    "The deposits total AMOUNT_2 and the securities total AMOUNT_1.",
    "AMOUNT_1 is outstanding in securities and AMOUNT_2 in deposits.",
    "7 overdue securities (AMOUNT_1) and 2 overdue deposits (AMOUNT_2).",
    "There are 7 securities, AMOUNT_1 in total, and 2 deposits, AMOUNT_2 in total.",
    "Securities: 7 overdue, AMOUNT_1. Deposits: 2 overdue, AMOUNT_2.",
    "Securities: 7, Deposits: 2",
    "**Securities:** 7 overdue, totalling AMOUNT_1\n**Deposits:** 2 overdue, totalling AMOUNT_2",
    "- Securities: 7 overdue, AMOUNT_1\n- Deposits: 2 overdue, AMOUNT_2",
    "Securities \u2014 7 overdue, AMOUNT_1; deposits \u2014 2 overdue, AMOUNT_2.",
    "For securities, 7 are overdue. For deposits, 2 are overdue.",
    "## Securities\n\n- Overdue: 7\n- Total: AMOUNT_1\n\n## Deposits\n\n- Overdue: 2\n"
    "- Total: AMOUNT_2",
    "- **Securities**\n  - 7 overdue\n- **Deposits**\n  - 2 overdue",
    "**Securities**\n7 overdue, AMOUNT_1\n\n**Deposits**\n2 overdue, AMOUNT_2",
    "AMOUNT_1 (securities) and AMOUNT_2 (deposits)",
    "| List | Overdue | Total |\n|---|---|---|\n| Securities | 7 | AMOUNT_1 |\n"
    "| Deposits | 2 | AMOUNT_2 |",
    "| | Securities | Deposits |\n|---|---|---|\n| Overdue | 7 | 2 |\n"
    "| Total | AMOUNT_1 | AMOUNT_2 |",
]


@pytest.mark.parametrize("text", _CLEAR)
def test_figures_swapped_between_the_lists_are_unsupported(text) -> None:
    assert _unsupported(text, _BOTH) == []
    assert _unsupported(_swapped(text), _BOTH) != []


def test_every_swapped_figure_is_named() -> None:
    assert _unsupported("7 overdue deposits and 2 overdue securities", _BOTH) == [
        ("count", "7"), ("count", "2"),
    ]
    assert _unsupported("Deposits total AMOUNT_1.", _BOTH) == [("amount_token", "AMOUNT_1")]


@pytest.mark.parametrize("text", [
    "Securities and deposits have 7 and 2 overdue respectively.",
    "Overdue securities and deposits: 7 and 2.",
    "You have 7 securities and 2 deposits, AMOUNT_1 and AMOUNT_2 in total.",
    "7 securities and 2 deposits are overdue, totalling AMOUNT_1 and AMOUNT_2.",
    "There are more securities than deposits: 7 and 2.",
    "The 7 overdue securities outnumber the 2 overdue deposits.",
    "Deposits: 2 overdue, compared with 7 on the other list.",
    "Securities: 7 overdue, against 2 for deposits.",
    "Apart from deposits, 7 are overdue.",
    "Excluding deposits 7 are overdue.",
    "In the deposits list, 2 securities are overdue.",
    "You have 2 overdue securities in the deposits list.",
    "Security D2026_03_4 is one of the 2, and its principal is AMOUNT_2.",
    "The security D2026_03_4 has a total of AMOUNT_2.",
    "Securities 7 Deposits 2",
    "Securities: 7 Deposits: 2",
    "Overdue deposits\n- 2 in all\n\nThe other list has 7.",
    "- Deposits: 2\n- Across both lists the larger total is AMOUNT_1",
    "| List | Overdue securities | Total |\n|---|---|---|\n| Deposits | 2 | AMOUNT_2 |",
    "| Metric | Securities | Deposits |\n|---|---|---|\n| Overdue securities | 7 | 2 |",
    "AMOUNT_1 and AMOUNT_2 are the totals of securities and deposits.",
    "Your 2 deposits are due in 7 days.",
    "**Deposits**\n2 overdue\nAMOUNT_1 is the larger total.",
    "**Deposits**\n- D2026_03_4: AMOUNT_2, the same borrower as 2026_03_1 (AMOUNT_1)",
    "Deposits: D2026_03_4 for AMOUNT_2, and the same person has 2026_03_1 for AMOUNT_1.",
    "In deposits, D2026_03_4 is AMOUNT_2, and in the main list 2026_03_1 is AMOUNT_1.",
    "Deposits: 2 overdue, AMOUNT_2 (separate from the AMOUNT_1 above).",
    "Deposits\n- 2 overdue, AMOUNT_2\n- The 7 above are separate",
])
def test_a_correct_answer_about_both_lists_is_not_refused(text) -> None:
    assert _unsupported(text, _BOTH) == []


def test_a_total_said_of_both_lists_is_not_tied_to_the_empty_one() -> None:
    ctx = [{"security_list": _SECURITY_RESULT, "deposit_list": {"count": 0, "ref_ids": []}}]
    for text in (
        "There are 7 securities and 0 deposits, AMOUNT_1 in total.",
        "7 overdue securities and 0 overdue deposits totalling AMOUNT_1.",
        "AMOUNT_1 across 0 deposits and 7 securities.",
    ):
        assert _unsupported(text, ctx) == [], text


def test_the_question_and_an_unlisted_result_support_either_list() -> None:
    ctx = [*_BOTH, {"days_left": 9}, "show the top 5 deposits over AMOUNT_3"]
    assert _unsupported("The top 5 deposits over AMOUNT_3 come to 2 deposits.", ctx) == []
    assert _unsupported("9 deposits", ctx) == []


def test_a_formatted_amount_does_not_support_the_wrong_list() -> None:
    ctx = [*_BOTH, {"ok": True, "formatted": "AMOUNT_1"}]
    assert _unsupported("Securities total AMOUNT_1.", ctx) == []
    assert _unsupported("Deposits total AMOUNT_1.", ctx) == [("amount_token", "AMOUNT_1")]


def test_with_one_list_in_the_context_the_list_word_is_not_checked() -> None:
    assert _unsupported("7 deposits", [{"security_list": _SECURITY_RESULT}]) == []


_SWAPPED_TEXT = "7 overdue deposits and 2 overdue securities"
_RIGHT_TEXT = "2 overdue deposits and 7 overdue securities"


def test_results_of_two_calls_that_each_name_a_list_are_told_apart() -> None:
    def rows(result):
        return {k: v for k, v in result.items() if k != "ref_ids"}

    events = [
        _act("query_securities", {"list": "security_list"}), _obs(rows(_SECURITY_RESULT)),
        _act("query_securities", {"list": "deposit_list"}), _obs(rows(_DEPOSIT_RESULT)),
    ]
    ctx = g.turn_context(events)
    assert _unsupported(_RIGHT_TEXT, ctx) == []
    assert _unsupported(_SWAPPED_TEXT, ctx) == [("count", "7"), ("count", "2")]
    scores = g.production_scores(events, [_completion(_SWAPPED_TEXT)])
    assert scores["facts_unsupported"] == 2


def test_a_flat_result_shows_its_list_by_its_ids_or_its_own_list_value() -> None:
    """An earlier turn's result comes without its call, and a proposal names its list."""
    by_ids = [_SECURITY_RESULT, _DEPOSIT_RESULT]
    proposal = {"list": "deposit_list", "item_count": 2, "items": [{"ref_id": "D2026_03_4"}]}
    for ctx in (by_ids, [_SECURITY_RESULT, proposal]):
        assert _unsupported(_RIGHT_TEXT, ctx) == []
        assert _unsupported(_SWAPPED_TEXT, ctx) == [("count", "7"), ("count", "2")]


def test_a_result_that_names_its_own_list_is_not_filed_under_the_list_asked_for() -> None:
    """The user's word can overrule the model's `list` argument (Q225)."""
    draft = {"ok": True, "list": "deposit_list", "amount": "AMOUNT_9"}
    events = [_act("create_security", {"list": "security_list"}), _obs(draft)]
    ctx = [*_BOTH, *g.turn_context(events)]
    assert ("amount_token", "AMOUNT_9") not in _unsupported("A new deposit of AMOUNT_9.", ctx)
    assert _unsupported("A new security of AMOUNT_9.", ctx) != []
