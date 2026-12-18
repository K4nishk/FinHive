"""How fast one person may ask Ask FinHive on the hosted service (lane ASK-WEB; OWASP API4).

A turn can make up to six model calls, and each call spends credit, so the hosted service
paces the questions before the daily call cap (Q21) is anywhere near: at most `PER_USER`
questions in `WINDOW_SECONDS` for one signed-in person, and at most `PER_CLIENT` for one client
address (an IPv6 client counts by its /64, like the sign-in throttle).

Like `SignInThrottle` it counts in memory, in a sliding window, with a hard cap on the keys kept
(the least recently used goes first) and no name, email or question text: a key is a user id or
an address. A restart forgets the counts; the daily cap does not (it counts in the database).
Hosted-phase debt, as for the sign-in throttle: the counts are per worker, not shared.
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable

WINDOW_SECONDS = 60.0
PER_USER = 6
PER_CLIENT = 12
MAX_KEYS = 10_000


class AskThrottle:
    def __init__(
        self,
        *,
        per_user: int = PER_USER,
        per_client: int = PER_CLIENT,
        window_seconds: float = WINDOW_SECONDS,
        max_keys: int = MAX_KEYS,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._per_user = per_user
        self._per_client = per_client
        self._window = window_seconds
        self._max_keys = max_keys
        self._now = now
        self._seen: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def _live(self, key: str, now: float) -> deque[float]:
        window = self._seen.get(key)
        if window is None:
            return deque()
        while window and now - window[0] >= self._window:
            window.popleft()
        return window

    def begin(self, user_id: str, client: str) -> int | None:
        """Count one question. None: it may go on. Otherwise the whole seconds to wait (the
        route answers 429 with that `Retry-After`) and nothing is counted: a refused question
        does not lengthen its own wait."""
        now = self._now()
        keys = ((f"u:{user_id}", self._per_user), (f"c:{client}", self._per_client))
        with self._lock:
            waits = []
            for key, limit in keys:
                window = self._live(key, now)
                if len(window) >= limit:
                    waits.append(window[0] + self._window - now)
            if waits:
                return max(1, math.ceil(max(waits)))
            for key, _limit in keys:
                if key not in self._seen:
                    while len(self._seen) >= self._max_keys:
                        self._seen.popitem(last=False)
                    self._seen[key] = deque()
                self._seen[key].append(now)
                self._seen.move_to_end(key)
            return None


__all__ = ["MAX_KEYS", "PER_CLIENT", "PER_USER", "WINDOW_SECONDS", "AskThrottle"]
