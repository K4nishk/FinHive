"""Failed sign-in limits, per client and per account (wave 4, lane W-S; OWASP API2 and API4).

`SignInThrottle` counts FAILED sign-ins in a sliding window. Two counters guard every
attempt: one for the caller's address and one for the account, and either being full locks
the attempt out until its oldest failure leaves the window.

The account key is the SHA-256 of the normalised email and it is made for every attempt,
whether or not the account exists. So the answer never depends on which accounts exist: an
unknown email locks out after the same number of failures as a real one, and no email text is
kept in memory or reaches a log line, a body or a metric (rule 9).

A check and its count are one locked step (`begin`): the failure is recorded BEFORE the
password is verified and given back if the password was right, so a burst of requests at once
cannot all pass the check (review S1).

Memory is bounded two ways. A locked client is refused before anything is recorded, so one
address can create at most `max_failures` account keys per window. And a hard `max_keys` cap
is a backstop: it drops expired keys, then the oldest key that is not locked, and refuses a
new key when every key is locked.

Hosted mode (lane HFIX-FU, democloud S2): the account's emails are public, so a lock-out that
counts per account alone lets a stranger lock `owner@` out from any address. With
`per_client_accounts` the lock-out counts per account AND client address: one address's failures
lock that address out of that account, nobody else. A per-account CEILING (`ceiling` failures
across all addresses) never LOCKS the account: past it, `pace` lets one attempt a second through
and tells the route to answer the rest 429 `Retry-After: 1`, which slows a spread guess without
ever locking the owner out and without a thread asleep in the route (C2 review S6).

Memory only: a restart forgets the counts. Hosted-phase debt: key the client counter by the
real peer behind the proxy, and keep the counts where every worker sees them.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
MAX_KEYS = 10_000
# Hosted mode: failures on one account, across every address, after which only one attempt per
# CEILING_DELAY_SECONDS goes through. It never locks the account: a second later the owner's
# correct password signs in.
ACCOUNT_CEILING = 25
CEILING_DELAY_SECONDS = 1.0


def account_key(email: str) -> str:
    """The account counter's key: a digest of the normalised email, never the email."""
    return "a:" + hashlib.sha256(email.strip().lower().encode()).hexdigest()


def client_key(client: str) -> str:
    return "c:" + client


def account_client_key(email: str, client: str) -> str:
    """Hosted mode: the account counter of one client address (a digest, never the email)."""
    return account_key(email) + "|" + client


def ceiling_key(email: str) -> str:
    """Hosted mode: the account's failures from every address. Counts, never locks."""
    return "t:" + hashlib.sha256(email.strip().lower().encode()).hexdigest()


class SignInThrottle:
    def __init__(
        self,
        *,
        max_failures: int = MAX_FAILURES,
        window_seconds: float = WINDOW_SECONDS,
        max_keys: int = MAX_KEYS,
        now: Callable[[], float] = time.monotonic,
        per_client_accounts: bool = False,
        ceiling: int = ACCOUNT_CEILING,
    ) -> None:
        self._per_client = per_client_accounts
        self._ceiling = ceiling
        self._max = max_failures
        self._window = window_seconds
        self._max_keys = max_keys
        self._now = now
        self._failures: dict[str, deque[float]] = {}
        self._last_paced: dict[str, float] = {}  # ceiling key -> when the last attempt went through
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

    def _make_room(self, now: float) -> bool:
        """Free one slot for a new key. Expired keys go first, then the oldest key that is
        NOT locked: a locked key is never evicted, or a flood of other keys would clear a
        lock. False when every key is locked (the caller then refuses the new one)."""
        for key in list(self._failures):
            self._live(key, now)
        if len(self._failures) < self._max_keys:
            return True
        for key, failures in self._failures.items():
            if key.startswith("t:") or len(failures) < self._max:  # a ceiling key never locks
                del self._failures[key]
                return True
        return False

    def _account(self, client: str, email: str) -> str:
        return account_client_key(email, client) if self._per_client else account_key(email)

    def _counted(self, client: str, email: str) -> tuple[str, ...]:
        """The keys an attempt is counted in: the two that can lock, and in hosted mode the
        ceiling (which never does)."""
        keys = (client_key(client), self._account(client, email))
        return (*keys, ceiling_key(email)) if self._per_client else keys

    def pace(self, email: str, client: str = "") -> int | None:
        """Hosted mode, past the account's ceiling: one attempt per CEILING_DELAY_SECONDS goes
        through across ALL clients; the others get the whole seconds to wait (the route answers
        429 with that `Retry-After`) and nothing is counted. None: this attempt may go on (and,
        past the ceiling, it is the one for this second). Always None outside hosted mode and
        below the ceiling. A rate, not a lock-out: the owner is always let in one a second.
        A `client` that is locked out does not take that second's place: `begin` refuses it."""
        if not self._per_client:
            return None
        with self._lock:
            now = self._now()
            key = ceiling_key(email)
            if len(self._live(key, now)) < self._ceiling:
                self._last_paced.pop(key, None)
                return None
            if any(
                len(self._live(k, now)) >= self._max
                for k in (client_key(client), self._account(client, email))
            ):
                return None
            last = self._last_paced.get(key)
            if last is not None and now - last < CEILING_DELAY_SECONDS:
                return max(1, math.ceil(CEILING_DELAY_SECONDS - (now - last)))
            if len(self._last_paced) >= self._max_keys:  # a backstop: forget the oldest
                self._last_paced.pop(next(iter(self._last_paced)))
            self._last_paced[key] = now
            return None

    def begin(self, client: str, email: str) -> tuple[int | None, float | None]:
        """Check and reserve in ONE locked step (review S1). Returns `(wait, None)` when the
        attempt is locked out: whole seconds until a new one is allowed, nothing recorded.
        Otherwise `(None, stamp)`: the attempt has ALREADY been counted as a failure, so
        however many requests arrive at once, at most `max_failures` pass. The caller hands
        `stamp` to `succeed` or `abandon`. Reads the counters only: it never looks the
        account up."""
        now = self._now()
        keys = self._counted(client, email)
        with self._lock:
            waits = []
            for key in keys[:2]:  # the ceiling key (third) never locks
                failures = self._live(key, now)
                if len(failures) >= self._max:
                    waits.append(failures[0] + self._window - now)
            if waits:
                return max(1, math.ceil(max(waits))), None
            for key in keys:
                if key not in self._failures:
                    if len(self._failures) >= self._max_keys and not self._make_room(now):
                        return max(1, math.ceil(self._window)), None
                    self._failures[key] = deque()
                self._failures[key].append(now)
            return None, now

    def _release(self, key: str, stamp: float) -> None:
        failures = self._failures.get(key)
        if failures is None:
            return
        with contextlib.suppress(ValueError):
            failures.remove(stamp)
        if not failures:
            del self._failures[key]

    def succeed(self, client: str, email: str, stamp: float) -> None:
        """A correct password: the account's failures are cleared, and this attempt is taken
        off the client's count. The client's OTHER failures stay, so a person who owns one
        account cannot reset the count of their guesses at another."""
        with self._lock:
            self._failures.pop(self._account(client, email), None)
            self._release(client_key(client), stamp)
            if self._per_client:
                self._release(ceiling_key(email), stamp)

    def abandon(self, client: str, email: str, stamp: float) -> None:
        """The attempt did not reach a verdict (the provider failed): give both counts back."""
        with self._lock:
            for key in self._counted(client, email):
                self._release(key, stamp)


__all__ = [
    "ACCOUNT_CEILING",
    "CEILING_DELAY_SECONDS",
    "MAX_FAILURES",
    "WINDOW_SECONDS",
    "SignInThrottle",
    "account_key",
]
