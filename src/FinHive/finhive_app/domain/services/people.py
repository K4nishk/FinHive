"""Who is the same person (Q215): the same name, without case or extra spaces. A near name is never
taken as the same person; it is only pointed out, for the owner to decide."""

from __future__ import annotations

from collections.abc import Iterable

MAX_NEAR = 2  # letters added, dropped or changed
_MAX_COMPARED = 60  # a longer name is compared exactly only


def person_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _allowed(key: str) -> int:
    """How far off a name may be: two letters in a five-letter name is another name."""
    return MAX_NEAR if len(key) >= 8 else 1


def _parts(length: int) -> list[tuple[int, int]]:
    """Start and end of `MAX_NEAR + 1` parts of a name. `MAX_NEAR` changes leave one part whole."""
    count = MAX_NEAR + 1
    return [(length * i // count, length * (i + 1) // count) for i in range(count)]


def distance(a: str, b: str, limit: int = _MAX_COMPARED) -> int | None:
    """Letters to add, drop or change to turn one into the other; None when over `limit`."""
    start, end_a, end_b = 0, len(a), len(b)
    while start < end_a and start < end_b and a[start] == b[start]:
        start += 1
    while end_a > start and end_b > start and a[end_a - 1] == b[end_b - 1]:
        end_a, end_b = end_a - 1, end_b - 1
    a, b = a[start:end_a], b[start:end_b]
    if abs(len(a) - len(b)) > limit:
        return None
    over = limit + 1
    row = [min(j, over) for j in range(len(b) + 1)]
    for i, x in enumerate(a, start=1):
        # Only the cells within `limit` of the diagonal can end within `limit`.
        new = [over] * (len(b) + 1)
        if i <= limit:
            new[0] = i
        for j in range(max(1, i - limit), min(len(b), i + limit) + 1):
            new[j] = min(row[j] + 1, new[j - 1] + 1, row[j - 1] + (x != b[j - 1]), over)
        if min(new) > limit:
            return None
        row = new
    return row[-1] if row[-1] <= limit else None


class NearNames:
    """Finds the one closest known name, if any is close. It keeps three small entries for each
    name: an index of every shortened spelling took 0.6 MB for one name of 60 letters, so a list
    of long names could use up the server's memory."""

    def __init__(self, keys: Iterable[str]) -> None:
        self._by_part: dict[tuple[int, int, str], list[str]] = {}
        self._by_words: dict[tuple[str, ...], str] = {}
        for key in dict.fromkeys(keys):
            self._by_words.setdefault(tuple(sorted(key.split())), key)
            if len(key) <= _MAX_COMPARED:
                for start, end in _parts(len(key)):
                    self._by_part.setdefault((len(key), start, key[start:end]), []).append(key)

    def find(self, key: str) -> str | None:
        same_words = self._by_words.get(tuple(sorted(key.split())))
        if same_words is not None:  # "mehta ravi" for "ravi mehta"
            return same_words
        if len(key) > _MAX_COMPARED:
            return None
        limit = _allowed(key)
        candidates = {
            known
            for length in range(max(0, len(key) - limit), len(key) + limit + 1)
            for start, end in _parts(length)
            for at in range(max(0, start - limit), start + limit + 1)
            for known in self._by_part.get((length, start, key[at : at + end - start]), ())
        }
        near = [(off, k) for k in candidates if (off := distance(key, k, limit)) is not None]
        return min(near)[1] if near else None
