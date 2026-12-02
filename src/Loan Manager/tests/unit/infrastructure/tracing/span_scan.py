"""The span scan: every exported string, checked for the ledger's names and amounts."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from decimal import Decimal

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def find_leaks(
    strings: Iterable[tuple[str, str, str]],
    names: Sequence[str],
    amounts: Sequence[int],
) -> list[str]:
    """One line per hit: `span:key: name 'x'` or `amount N`. Names match whole
    words, case-insensitive; amounts match as digits with or without commas
    (so 2,50,000 and 250000 both hit)."""
    name_res = [
        (n, re.compile(r"(?<![0-9a-z])" + re.escape(n.casefold()) + r"(?![0-9a-z])")) for n in names
    ]
    wanted = {Decimal(a) for a in amounts}
    hits: list[str] = []
    for span, key, value in strings:
        folded = value.casefold()
        for name, rx in name_res:
            if rx.search(folded):
                hits.append(f"{span}:{key}: name {name!r}")
        for run in _NUM.findall(value):
            if Decimal(run.replace(",", "")) in wanted:
                hits.append(f"{span}:{key}: amount {run}")
    return hits
