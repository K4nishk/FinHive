"""A masking check for exported text.

The model router's `MaskingGate` (lane F) is the production gate and is passed
to the tracers. `PatternMaskingGate` is a self-contained one for tests, for
the span scan and for a tracer built before lane F's gate is wired: it flags
any raw money amount (the tokeniser's `MONEY_RE`), any known amount, and any
known name, whole word, case-insensitive. Tokens (B001, AMOUNT_1) pass.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from loan_manager.application.agent.grounding import raw_money_leak
from loan_manager.application.agent.llm_router import MaskingViolation

_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_OPAQUE_KEYS = frozenset({"id", "tool_call_id", "call_id"})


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


class PatternMaskingGate:
    def __init__(
        self, names: Iterable[str] = (), amounts: Iterable[int | str | Decimal] = ()
    ) -> None:
        cleaned = sorted({n.strip().casefold() for n in names if n and n.strip()}, key=len)
        self._name_res = [
            re.compile(r"(?<![0-9a-z])" + re.escape(n) + r"(?![0-9a-z])") for n in cleaned
        ]
        self._amounts = {Decimal(str(a)).normalize() for a in amounts}

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None:
        for text in _strings(list(messages)):
            if self._leaks(text):
                raise MaskingViolation("masking check failed")  # no text, by design

    def _leaks(self, text: str) -> bool:
        if raw_money_leak(text):
            return True
        folded = text.casefold()
        if any(rx.search(folded) for rx in self._name_res):
            return True
        for run in _NUMBER_RE.findall(text):
            try:
                if Decimal(run.replace(",", "")).normalize() in self._amounts:
                    return True
            except InvalidOperation:
                continue
        return False
