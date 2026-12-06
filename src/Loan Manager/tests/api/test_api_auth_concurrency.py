"""Sign-in under concurrent requests (wave 4, lane W-S fix cycle; review S1 and S2).

A stand-in provider takes the place of argon2 so the tests can hold a sign-in open and count
how many requests reach the password check.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi.testclient import TestClient
from loan_manager.api.app import create_app
from loan_manager.api.routers import auth as auth_routes
from loan_manager.application.interfaces.identity import InvalidCredentialsError
from loan_manager.infrastructure.auth.throttle import MAX_FAILURES

TOKEN = "/api/auth/token"  # noqa: S105 - a URL path
BODY = {"email": "owner@finhive.local", "password": "wrong-password"}  # noqa: S105


class SlowProvider:
    """Every password is wrong. Counts the calls that reach it and the most at once."""

    name = "local"

    def __init__(self, delay: float = 0.05, gate: threading.Event | None = None) -> None:
        self.delay, self.gate = delay, gate
        self.calls = self.inside = self.most_inside = 0
        self.entered = threading.Semaphore(0)
        self._lock = threading.Lock()

    def sign_in(self, email, password):
        with self._lock:
            self.calls += 1
            self.inside += 1
            self.most_inside = max(self.most_inside, self.inside)
        self.entered.release()
        try:
            if self.gate is not None:
                self.gate.wait(timeout=10)
            else:
                time.sleep(self.delay)
            raise InvalidCredentialsError("invalid credentials")
        finally:
            with self._lock:
                self.inside -= 1


def _app(provider):
    container = SimpleNamespace(identity_provider=lambda: provider)
    return create_app(container, extra_routers=(auth_routes.router,))


def _post(app, host="10.0.0.1"):
    client = TestClient(app, raise_server_exceptions=False, client=(host, 50000))
    return client.post(TOKEN, json=BODY)


def test_concurrent_wrong_passwords_never_exceed_the_failure_limit(monkeypatch):
    """S1: check and reserve are one step, so 24 requests at once let only 5 reach the check."""
    monkeypatch.setattr(auth_routes, "_VERIFY_SLOTS", threading.BoundedSemaphore(100))
    provider = SlowProvider()
    app = _app(provider)
    with ThreadPoolExecutor(24) as pool:
        codes = [r.status_code for r in pool.map(lambda _: _post(app), range(24))]
    assert codes.count(401) == MAX_FAILURES
    assert codes.count(429) == 24 - MAX_FAILURES
    assert provider.calls == MAX_FAILURES


def test_the_limit_holds_with_the_argon2_slots_in_place_too():
    provider = SlowProvider()
    app = _app(provider)
    with ThreadPoolExecutor(24) as pool:
        codes = [r.status_code for r in pool.map(lambda _: _post(app), range(24))]
    assert codes.count(401) <= MAX_FAILURES
    assert set(codes) <= {401, 429}
    assert provider.calls <= MAX_FAILURES


def test_a_third_concurrent_sign_in_is_refused_before_the_password_check():
    """S2: two password checks at once at most (each one holds 64 MiB)."""
    gate = threading.Event()
    provider = SlowProvider(gate=gate)
    app = _app(provider)
    with ThreadPoolExecutor(3) as pool:
        # different clients, so the failure limit is not what answers
        first = pool.submit(_post, app, "10.0.0.1")
        second = pool.submit(_post, app, "10.0.0.2")
        assert provider.entered.acquire(timeout=10) and provider.entered.acquire(timeout=10)
        third = _post(app, "10.0.0.3")
        gate.set()
        assert first.result().status_code == second.result().status_code == 401
    assert third.status_code == 429
    assert third.json()["code"] == "rate_limited"
    assert third.headers["retry-after"] == "1"
    assert provider.calls == 2 and provider.most_inside == 2


def test_a_busy_refusal_looks_the_same_for_every_account():
    gate = threading.Event()
    provider = SlowProvider(gate=gate)
    app = _app(provider)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(_post, app, f"10.0.0.{n}") for n in (1, 2)]
        assert provider.entered.acquire(timeout=10) and provider.entered.acquire(timeout=10)
        client = TestClient(app, client=("10.0.0.9", 50000))
        known = client.post(TOKEN, json=BODY)
        made_up = client.post(TOKEN, json={**BODY, "email": "nobody@finhive.local"})
        gate.set()
        [f.result() for f in futures]
    assert known.status_code == made_up.status_code == 429
    assert known.json() == made_up.json() and known.headers["retry-after"] == "1"


def test_a_refused_attempt_for_want_of_a_slot_does_not_count_as_a_failure():
    gate = threading.Event()
    provider = SlowProvider(gate=gate)
    app = _app(provider)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(_post, app, f"10.0.0.{n}") for n in (1, 2)]
        assert provider.entered.acquire(timeout=10) and provider.entered.acquire(timeout=10)
        for _ in range(MAX_FAILURES + 2):
            assert _post(app, "10.0.0.9").status_code == 429
        gate.set()
        [f.result() for f in futures]
    # the busy refusals left no failure behind: the first real attempt is a plain 401
    provider.gate = None
    provider.delay = 0
    assert _post(app, "10.0.0.9").status_code == 401


def test_a_provider_failure_gives_back_the_slot_and_the_failure_count():
    class Broken:
        def sign_in(self, email, password):
            raise RuntimeError("boom")

    app = _app(Broken())
    # more than the two slots AND more than the five failures: a leaked slot or a kept count
    # would turn these into 429
    for _ in range(MAX_FAILURES + 2):
        assert _post(app).status_code == 500
