"""SignInThrottle (wave 4, lane W-S). OWASP API2 and API4: failed sign-ins are limited per
client and per account, with no way to tell a real account from a made-up one, and a check and
its count are one step (review S1)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from finhive_app.infrastructure.auth.throttle import (
    ACCOUNT_CEILING,
    CEILING_DELAY_SECONDS,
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
    """`times` wrong passwords: each is checked, counted at once, and left counted."""
    for _ in range(times):
        wait, stamp = throttle.begin(client, email)
        assert wait is None and stamp is not None, "the attempt was locked out"


def _wait(throttle, client="10.0.0.1", email=EMAIL):
    """The wait an attempt would get; None when it may go ahead (it is given back at once)."""
    wait, stamp = throttle.begin(client, email)
    if stamp is not None:
        throttle.abandon(client, email, stamp)
    return wait


def test_it_allows_up_to_the_limit_then_locks(throttle):
    _fail(throttle, times=MAX_FAILURES - 1)
    assert _wait(throttle) is None
    _fail(throttle)
    assert _wait(throttle) is not None


def test_a_locked_attempt_is_not_counted(throttle):
    _fail(throttle, times=MAX_FAILURES)
    for _ in range(20):
        wait, stamp = throttle.begin("10.0.0.1", EMAIL)
        assert wait is not None and stamp is None
    assert len(throttle._failures[account_key(EMAIL)]) == MAX_FAILURES


def test_the_account_locks_from_any_client(throttle):
    for number in range(MAX_FAILURES):
        _fail(throttle, client=f"10.0.0.{number}")
    assert _wait(throttle, "10.9.9.9") is not None


def test_the_client_locks_whichever_account_it_tries(throttle):
    for number in range(MAX_FAILURES):
        _fail(throttle, email=f"user{number}@finhive.local")
    assert _wait(throttle, email="someone-else@finhive.local") is not None
    assert _wait(throttle, "10.0.0.2", "someone-else@finhive.local") is None


def test_the_email_is_normalised_so_case_and_spaces_do_not_dodge_the_lock(throttle):
    for variant in (EMAIL, EMAIL.upper(), f" {EMAIL} ", EMAIL.title(), EMAIL):
        _fail(throttle, client=variant, email=variant)
    assert _wait(throttle, "10.9.9.9", f"  {EMAIL.upper()}") is not None


def test_retry_after_counts_down_to_the_oldest_failure_leaving_the_window(throttle, clock):
    _fail(throttle, times=MAX_FAILURES)
    assert _wait(throttle) == WINDOW_SECONDS
    clock.now += 100
    assert _wait(throttle) == WINDOW_SECONDS - 100
    clock.now += WINDOW_SECONDS - 100
    assert _wait(throttle) is None


def test_a_wait_is_never_less_than_one_second(throttle, clock):
    _fail(throttle, times=MAX_FAILURES)
    clock.now += WINDOW_SECONDS - 0.2
    assert _wait(throttle) == 1


def test_a_success_clears_the_account_and_this_attempt_but_not_the_clients_other_failures(
    throttle,
):
    _fail(throttle, times=MAX_FAILURES - 2)
    wait, stamp = throttle.begin("10.0.0.1", EMAIL)
    throttle.succeed("10.0.0.1", EMAIL, stamp)
    # the account starts again; the client keeps the failures it had BEFORE the success
    assert account_key(EMAIL) not in throttle._failures
    assert len(throttle._failures["c:10.0.0.1"]) == MAX_FAILURES - 2
    _fail(throttle, client="10.0.0.2", times=MAX_FAILURES - 1)
    assert _wait(throttle, "10.0.0.2") is None
    _fail(throttle, email="x@finhive.local", times=2)  # the client is back at its limit
    assert _wait(throttle, email="other@finhive.local") is not None


def test_a_made_up_account_locks_exactly_like_a_real_one(throttle):
    # the throttle never sees whether the account exists, so it cannot answer differently
    for email in (EMAIL, "nobody@finhive.local"):
        fresh = SignInThrottle(now=throttle._now)
        _fail(fresh, email=email, times=MAX_FAILURES)
        assert _wait(fresh, "10.0.0.9", email) == WINDOW_SECONDS


def test_an_abandoned_attempt_gives_both_counts_back(throttle):
    wait, stamp = throttle.begin("10.0.0.1", EMAIL)
    throttle.abandon("10.0.0.1", EMAIL, stamp)
    assert throttle._failures == {}


def test_concurrent_attempts_let_only_the_limit_through(throttle):
    """S1: check and count are one locked step, so a burst cannot all pass the check."""
    start = threading.Barrier(24)

    def attempt(_):
        start.wait()
        return throttle.begin("10.0.0.1", EMAIL)

    with ThreadPoolExecutor(24) as pool:
        results = list(pool.map(attempt, range(24)))
    assert sum(1 for _, stamp in results if stamp is not None) == MAX_FAILURES
    assert sum(1 for wait, _ in results if wait is not None) == 24 - MAX_FAILURES


def test_the_table_is_bounded_and_drops_expired_then_unlocked_keys(clock):
    small = SignInThrottle(max_keys=10, now=clock)
    for number in range(50):
        _fail(small, f"10.0.{number // 250}.{number % 250}", f"u{number}@finhive.local")
    assert len(small._failures) <= 10


def test_a_flood_of_new_keys_never_evicts_a_locked_one(clock):
    small = SignInThrottle(max_keys=10, now=clock)
    _fail(small, "10.9.9.9", EMAIL, times=MAX_FAILURES)  # locked: both its keys are full
    for number in range(500):
        small.begin(f"10.1.{number // 250}.{number % 250}", f"u{number}@finhive.local")
    assert _wait(small, "10.9.9.9", EMAIL) is not None


def test_a_table_full_of_locked_keys_refuses_a_new_key_with_the_generic_wait(clock):
    small = SignInThrottle(max_keys=2, now=clock)
    _fail(small, "10.9.9.9", EMAIL, times=MAX_FAILURES)  # takes both slots, both locked
    wait, stamp = small.begin("10.0.0.5", "new@finhive.local")
    assert stamp is None and wait == WINDOW_SECONDS
    assert len(small._failures) == 2


def test_expired_keys_are_dropped_to_make_room(clock):
    small = SignInThrottle(max_keys=2, now=clock)
    _fail(small, "10.9.9.9", EMAIL, times=MAX_FAILURES)
    clock.now += WINDOW_SECONDS + 1
    wait, stamp = small.begin("10.0.0.5", "new@finhive.local")
    assert wait is None and stamp is not None


def test_no_email_is_kept_in_memory(throttle):
    _fail(throttle, email="secret.person@finhive.local")
    assert not any("secret.person" in key for key in throttle._failures)
    assert account_key("Secret.Person@finhive.local ") in throttle._failures


# ---- hosted mode: per account AND client address (lane HFIX-FU, democloud S2) -----------------


@pytest.fixture
def hosted(clock):
    return SignInThrottle(now=clock, per_client_accounts=True)


def test_hosted_one_clients_failures_do_not_lock_another_client_out_of_the_account(hosted):
    _fail(hosted, client="198.51.100.1", times=MAX_FAILURES)
    assert _wait(hosted, "198.51.100.1") is not None  # client A is locked
    assert _wait(hosted, "198.51.100.2") is None  # client B signs in to the same account


def test_hosted_a_spread_attack_never_locks_the_account_but_slows_it(hosted):
    for number in range(ACCOUNT_CEILING):
        _fail(hosted, client=f"198.51.100.{number}")
    assert hosted.pace(EMAIL) is None  # the first attempt past the ceiling is let through ...
    assert hosted.pace(EMAIL) == 1  # ... then one per second per account, across all clients
    assert _wait(hosted, "203.0.113.9") is None  # the owner is still let in (never locked out)
    assert hosted.pace("someone-else@finhive.local") is None


def test_hosted_below_the_ceiling_there_is_no_delay(hosted):
    for number in range(ACCOUNT_CEILING - 1):
        _fail(hosted, client=f"198.51.100.{number}")
    assert hosted.pace(EMAIL) is None and hosted.pace(EMAIL) is None  # no pacing below it


def test_hosted_past_the_ceiling_each_second_lets_one_attempt_through(hosted, clock):
    for number in range(ACCOUNT_CEILING):
        _fail(hosted, client=f"198.51.100.{number}")
    assert hosted.pace(EMAIL) is None
    clock.now += CEILING_DELAY_SECONDS / 2
    assert hosted.pace(EMAIL) == 1  # too soon
    clock.now += CEILING_DELAY_SECONDS
    assert hosted.pace(EMAIL) is None  # a second has passed: one more goes through


def test_hosted_the_ceiling_clears_as_the_window_passes(hosted, clock):
    for number in range(ACCOUNT_CEILING):
        _fail(hosted, client=f"198.51.100.{number}")
    clock.now += WINDOW_SECONDS + 1
    assert hosted.pace(EMAIL) is None and hosted.pace(EMAIL) is None


def test_hosted_a_right_password_gives_its_own_attempt_back_but_not_the_attackers(hosted):
    for number in range(ACCOUNT_CEILING - 1):
        _fail(hosted, client=f"198.51.100.{number}")
    _wait_, stamp = hosted.begin("203.0.113.9", EMAIL)  # this attempt reaches the ceiling
    assert hosted.pace(EMAIL) is None and hosted.pace(EMAIL) == 1  # paced
    hosted.succeed("203.0.113.9", EMAIL, stamp)
    assert hosted.pace(EMAIL) is None and hosted.pace(EMAIL) is None  # the attempt came back
    _fail(hosted, client="198.51.100.200")
    assert hosted.pace(EMAIL) is None and hosted.pace(EMAIL) == 1  # the attackers' count stayed


def test_hosted_abandon_gives_back_all_three_counts(hosted):
    _wait_, stamp = hosted.begin("198.51.100.1", EMAIL)
    hosted.abandon("198.51.100.1", EMAIL, stamp)
    assert hosted._failures == {}


def test_a_ceiling_key_is_never_what_keeps_the_store_from_taking_a_new_key(clock):
    small = SignInThrottle(now=clock, per_client_accounts=True, max_keys=3, max_failures=2)
    _fail(small, client="198.51.100.1", times=2)  # c:, a: and t: keys, each with 2 failures
    assert len(small._failures) == 3
    wait, stamp = small.begin("203.0.113.9", "fresh@finhive.local")  # the t: key may go
    assert wait is None and stamp is not None


def test_outside_hosted_mode_there_is_no_pacing_and_the_account_key_is_the_old_one(throttle):
    _fail(throttle, times=MAX_FAILURES)
    assert throttle.pace(EMAIL) is None and throttle.pace(EMAIL) is None
    assert set(throttle._failures) == {account_key(EMAIL), "c:10.0.0.1"}


def test_hosted_a_locked_client_cannot_use_up_the_accounts_one_attempt_a_second(hosted, clock):
    """Past the ceiling, one locked-out address could hammer and take every slot: the owner,
    somewhere else and with the right password, then got 429 for as long as it went on."""
    for n in range(ACCOUNT_CEILING):
        assert hosted.begin(f"198.51.100.{n // MAX_FAILURES}", EMAIL)[1] is not None
    for _ in range(3):
        clock.now += CEILING_DELAY_SECONDS
        assert hosted.pace(EMAIL, "198.51.100.0") is None  # not paced: `begin` refuses it
        assert hosted.begin("198.51.100.0", EMAIL)[0] > 1
        assert hosted.pace(EMAIL, "203.0.113.9") is None  # the slot is still the owner's
        assert hosted.pace(EMAIL, "203.0.113.10") == 1
