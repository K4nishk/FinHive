"""Failed sign-in limits, per client and per account (wave 4, lane W-S; OWASP API2 and API4).

`SignInThrottle` counts FAILED sign-ins in a sliding window. Two counters guard every
attempt: one for the caller's address and one for the account, and either being full locks
the attempt out until its oldest failure leaves the window.

The account key is the SHA-256 of the normalised email and it is made for every attempt,
whether or not the account exists. So the answer never depends on which accounts exist: an
unknown email locks out after the same number of failures as a real one, and no email text is
kept in memory or reaches a log line, a body or a metric (rule 9).

Memory is bounded two ways. A locked client is refused before anything is recorded, so one
address can create at most `max_failures` account keys per window. And a hard `max_keys` cap
is a backstop that drops the oldest keys, never the whole table.

Memory only: a restart forgets the counts. Hosted-phase debt: key the client counter by the
real peer behind the proxy, and keep the counts where every worker sees them.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
MAX_KEYS = 10_000


def account_key(email: str) -> str:
    """The account counter's key: a digest of the normalised email, never the email."""
    return "a:" + hashlib.sha256(email.strip().lower().encode()).hexdigest()


def client_key(client: str) -> str:
    return "c:" + client


class SignInThrottle:
    def __init__(
        self,
        *,
        max_failures: int = MAX_FAILURES,
        window_seconds: float = WINDOW_SECONDS,
        max_keys: int = MAX_KEYS,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._max_keys = max_keys
        self._now = now
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _live(self, key: str, now: float) -> deque[float]:
        """The failures of `key` still inside the window (the others are dropped)."""
        failures = self._failures.get(key)
        if failures is None:
            return deque()
        while failures and now - failures[0] >= self._window:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return deque()
        return failures

    def retry_after(self, client: str, email: str) -> int | None:
        """Whole seconds until a new attempt is allowed, or None when it may go ahead.
        Reads the counters only: it never looks the account up."""
        now = self._now()
        waits = []
        with self._lock:
            for key in (client_key(client), account_key(email)):
                failures = self._live(key, now)
                if len(failures) >= self._max:
                    waits.append(failures[0] + self._window - now)
        if not waits:
            return None
        return max(1, math.ceil(max(waits)))

    def record_failure(self, client: str, email: str) -> None:
        now = self._now()
        with self._lock:
            for key in (client_key(client), account_key(email)):
                failures = self._live(key, now)
                failures.append(now)
                self._failures[key] = failures
            while len(self._failures) > self._max_keys:
                del self._failures[next(iter(self._failures))]

    def record_success(self, email: str) -> None:
        """A correct password clears that ACCOUNT's failures. The client's stay, so a person
        who owns one account cannot reset the count of their guesses at another."""
        with self._lock:
            self._failures.pop(account_key(email), None)


__all__ = ["SignInThrottle", "MAX_FAILURES", "WINDOW_SECONDS", "account_key"]
