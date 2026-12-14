"""Clock -- the one seam for "today" and "now" in the application layer.

`SystemClock` is the production implementation and the only place in
`application/` allowed to call `date.today()` or read the wall clock. Every
use case that needs "today" for a status or ref-id computation takes a `Clock`
(defaulting to `SystemClock()`), so tests can pin a `FixedClock` instead of
monkeypatching the `date` builtin at each call site.

`now()` (wave 4, lane DEL) is the moment in UTC, timezone-aware: a report's
decision time and its expiry are counted from it (Q121, Q122).
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Protocol


class Clock(Protocol):
    def today(self) -> date: ...

    def now(self) -> datetime: ...


class SystemClock:
    def today(self) -> date:
        return date.today()

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FixedClock:
    """`today` as given; `now` as given, else midnight UTC of `today`."""

    def __init__(self, today: date, now: datetime | None = None) -> None:
        self._today = today
        self._now = now or datetime.combine(today, time(0), tzinfo=timezone.utc)

    def today(self) -> date:
        return self._today

    def now(self) -> datetime:
        return self._now
