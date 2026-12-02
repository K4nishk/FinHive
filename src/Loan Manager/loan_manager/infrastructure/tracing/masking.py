"""Masking checks for exported text.

PRODUCTION uses lane F's tokenising `MaskingGate` (built on the entity index).
`PatternMaskingGate` below is TEST-ONLY: a self-contained stand-in that flags
raw money, known amounts and known names. It is not a security control.

`screen_attributes` is the one function every tracer uses before a span leaves
or is built: it normalises text (NFKC, drop Unicode format characters, decode
`\\uXXXX` escapes, collapse whitespace), checks every key, name, status text and
string (sequences flattened), and refuses a bare number under a key that is not
on the numeric allowlist.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from loan_manager.application.agent.grounding import raw_money_leak
from loan_manager.application.agent.llm_router import MaskingGate, MaskingViolation

_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?")
_OPAQUE_KEYS = frozenset({"id", "tool_call_id", "call_id"})
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_SPACE_RE = re.compile(r"\s+")
_NUMBER_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|sixty|"
    "seventy|eighty|ninety|hundred|half|quarter|a"
)
_WORDED_MONEY_RE = re.compile(
    rf"\b(?:{_NUMBER_WORDS})\s+(?:hundred\s+)?(?:lakhs?|lacs?|crores?|thousand)\b"
)
# Parts of a name that are not distinctive on their own.
_COMMON_PARTS = frozenset(
    ["group", "traders", "trader", "logistics", "textiles", "holdings"]
    + ["circle", "desk", "chem", "sons", "and", "the"]
)


def normalise_for_check(text: str) -> str:
    """What a gate should see: compatibility-composed, no format characters
    (zero-width and similar), escapes decoded, one space between words."""
    out = _UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), text)
    out = unicodedata.normalize("NFKC", out)
    out = "".join(ch for ch in out if unicodedata.category(ch) != "Cf")
    return _SPACE_RE.sub(" ", out).strip()


def _strings(node: Any) -> Iterable[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, Mapping):
        for key, value in node.items():
            if key not in _OPAQUE_KEYS:
                yield from _strings(value)
    elif isinstance(node, (list, tuple, set, frozenset)):
        for value in node:
            yield from _strings(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _numbers(value: Any) -> Iterable[Any]:
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _numbers(item)
    elif _is_number(value):
        yield value


def _flatten(value: Any) -> Iterable[Any]:
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _flatten(item)
    else:
        yield value


def screen_attributes(
    gate: MaskingGate,
    attributes: Mapping[str, Any],
    *,
    names: Sequence[str] = (),
    numeric_ok: Any = None,
) -> bool:
    """True when everything in `attributes` and `names` passes. Never raises:
    a gate that fails to answer counts as a failure. `numeric_ok(key)` says
    whether a bare number may sit under that key."""
    try:
        texts: list[str] = list(names)
        for key, value in attributes.items():
            texts.append(str(key))
            for item in _flatten(value):
                if isinstance(item, str):
                    texts.append(item)
                elif _is_number(item):
                    if not (numeric_ok and numeric_ok(str(key))):
                        return False
                elif not isinstance(item, (bool, type(None))):
                    return False
                    return False
        if not texts:
            return True
        checked = [{"content": t} for t in texts]
        gate.check(checked)
        gate.check([{"content": normalise_for_check(t)} for t in texts])
        return True
    except Exception:  # noqa: BLE001 - cannot prove it is masked: fail closed
        return False


class PatternMaskingGate:
    """TEST-ONLY. See the module docstring."""

    def __init__(
        self, names: Iterable[str] = (), amounts: Iterable[int | str | Decimal] = ()
    ) -> None:
        cleaned = {normalise_for_check(n).casefold() for n in names if n and n.strip()}
        for name in list(cleaned):  # a bare first or last name leaks too
            words = name.split(" ")
            if len(words) > 1:
                cleaned.update(w for w in words if len(w) >= 4 and w not in _COMMON_PARTS)
        self._name_res = [
            re.compile(r"(?<![0-9a-z])" + re.escape(n) + r"(?![0-9a-z])")
            for n in sorted(cleaned, key=len)
        ]
        self._amounts = {Decimal(str(a)).normalize() for a in amounts}

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None:
        for text in _strings(list(messages)):
            if self._leaks(normalise_for_check(text)):
                raise MaskingViolation("masking check failed")  # no text, by design

    def _leaks(self, text: str) -> bool:
        if raw_money_leak(text):
            return True
        folded = text.casefold()
        if _WORDED_MONEY_RE.search(folded) or any(rx.search(folded) for rx in self._name_res):
            return True
        for run in _NUMBER_RE.findall(text):
            try:
                if Decimal(run.replace(",", "")).normalize() in self._amounts:
                    return True
            except InvalidOperation:
                continue
        return False
