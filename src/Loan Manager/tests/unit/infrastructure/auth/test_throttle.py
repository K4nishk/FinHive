"""SignInThrottle (wave 4, lane W-S). OWASP API2 and API4: failed sign-ins are limited per
client and per account, with no way to tell a real account from a made-up one."""

from __future__ import annotations

import pytest
from loan_manager.infrastructure.auth.throttle import (
    MAX_FAILURES,
    WINDOW_SECONDS,
    SignInThrottle,
    account_key,
)

EMAIL = "owner@finhive.local"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def throttle(clock):
    return SignInThrottle(now=clock)


def _fail(throttle, client="10.0.0.1", email=EMAIL, times=1):
    for _ in range(times):
        throttle.record_failure(client, email)


def test_it_allows_up_to_the_limit_then_locks(throttle):
    _fail(throttle, times=MAX_FAILURES - 1)
    assert throttle.retry_after("10.0.0.1", EMAIL) is None
    _fail(throttle)
    assert throttle.retry_after("10.0.0.1", EMAIL) is not None


def test_the_account_locks_from_any_client(throttle):
    for number in range(MAX_FAILURES):
        _fail(throttle, client=f"10.0.0.{number}")
    assert throttle.retry_after("10.9.9.9", EMAIL) is not None


def test_the_client_locks_whichever_account_it_tries(throttle):
    for number in range(MAX_FAILURES):
        _fail(throttle, email=f"user{number}@finhive.local")
    assert throttle.retry_after("10.0.0.1", "someone-else@finhive.local") is not None
    assert throttle.retry_after("10.0.0.2", "someone-else@finhive.local") is None


def test_the_email_is_normalised_so_case_and_spaces_do_not_dodge_the_lock(throttle):
    for variant in (EMAIL, EMAIL.upper(), f" {EMAIL} ", EMAIL.title(), EMAIL, EMAIL):
        _fail(throttle, client=variant, email=variant)
    assert throttle.retry_after("10.9.9.9", f"  {EMAIL.upper()}") is not None


def test_retry_after_counts_down_to_the_oldest_failure_leaving_the_window(throttle, clock):
    _fail(throttle, times=MAX_FAILURES)
    assert throttle.retry_after("10.0.0.1", EMAIL) == WINDOW_SECONDS
    clock.now += 100
    assert throttle.retry_after("10.0.0.1", EMAIL) == WINDOW_SECONDS - 100
    clock.now += WINDOW_SECONDS - 100
    assert throttle.retry_after("10.0.0.1", EMAIL) is None


def test_a_wait_is_never_less_than_one_second(throttle, clock):
    _fail(throttle, times=MAX_FAILURES)
    clock.now += WINDOW_SECONDS - 0.2
    assert throttle.retry_after("10.0.0.1", EMAIL) == 1


def test_a_success_clears_the_account_but_not_the_client(throttle):
    _fail(throttle, times=MAX_FAILURES - 1)
    throttle.record_success(EMAIL)
    # the account starts again; the client still holds its four failures
    _fail(throttle, client="10.0.0.2", email=EMAIL, times=MAX_FAILURES - 1)
    assert throttle.retry_after("10.0.0.2", EMAIL) is None
    _fail(throttle)
    assert throttle.retry_after("10.0.0.1", "other@finhive.local") is not None


def test_a_made_up_account_locks_exactly_like_a_real_one(throttle):
    # the throttle never sees whether the account exists, so it cannot answer differently
    for email in (EMAIL, "nobody@finhive.local"):
        throttle2 = SignInThrottle(now=throttle._now)
        _fail(throttle2, email=email, times=MAX_FAILURES)
        assert throttle2.retry_after("10.0.0.9", email) is not None
        assert throttle2.retry_after("10.0.0.9", email) == WINDOW_SECONDS


def test_the_table_is_bounded_and_drops_the_oldest_keys_first(clock):
    small = SignInThrottle(max_keys=10, now=clock)
    for number in range(50):
        small.record_failure(f"10.0.{number // 250}.{number % 250}", f"u{number}@finhive.local")
    assert len(small._failures) <= 10
    assert small.retry_after("10.0.0.49", "u49@finhive.local") is None  # newest kept, no lock yet


def test_no_email_is_kept_in_memory(throttle):
    _fail(throttle, email="secret.person@finhive.local")
    assert not any("secret.person" in key for key in throttle._failures)
    assert account_key("Secret.Person@finhive.local ") in throttle._failures
