"""Who is the same person (Q215): the same name, without case or extra spaces. A near name is never
taken as the same person; it is only pointed out, for the owner to decide."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import combinations

MAX_NEAR = 2  # letters added, dropped or changed
_MAX_COMPARED = 60  # a longer name is compared exactly only


def person_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _allowed(key: str) -> int:
    """How far off a name may be: two letters in a five-letter name is another name."""
    return MAX_NEAR if len(key) >= 8 else 1


def _shorter(key: str) -> set[str]:
    """`key` with up to `MAX_NEAR` letters dropped. Two names within that distance always share
    one of these, so candidates come from a lookup, not from comparing every pair."""
    if len(key) > _MAX_COMPARED:
        return {key}
    return {
        "".join(c for i, c in enumerate(key) if i not in drop)
        for n in range(MAX_NEAR + 1)
        for drop in combinations(range(len(key)), n)
    }


def distance(a: str, b: str) -> int:
    """Letters to add, drop or change to turn one into the other."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, start=1):
        above, row[0] = row[0], i
        for j, y in enumerate(b, start=1):
            above, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, above + (x != y))
    return row[-1]


class NearNames:
    """Finds the one closest known name, if any is close."""

    def __init__(self, keys: Iterable[str]) -> None:
        self._by_piece: dict[str, set[str]] = {}
        self._by_words: dict[tuple[str, ...], str] = {}
        for key in keys:
            self._by_words.setdefault(tuple(sorted(key.split())), key)
            for piece in _shorter(key):
                self._by_piece.setdefault(piece, set()).add(key)

    def find(self, key: str) -> str | None:
        same_words = self._by_words.get(tuple(sorted(key.split())))
        if same_words is not None:  # "mehta ravi" for "ravi mehta"
            return same_words
        candidates = {k for piece in _shorter(key) for k in self._by_piece.get(piece, ())}
        ranked = sorted((distance(key, k), k) for k in candidates)
        return ranked[0][1] if ranked and ranked[0][0] <= _allowed(key) else None
