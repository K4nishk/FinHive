"""Lane W-ACCT: password change, pending password and owner reset in the local provider.

Decisions: Q134 (no timed rotation: changes on demand), Q136 (a new password is pending until the
user confirms they saved it and signs in with it once), Q137 (only its argon2 hash is stored),
Q150 (audit lines without values), Q152 (a pending password is dropped after 24 hours, the old one
stays; a completed change signs out the user's other sessions), Q153 (an owner reset is
immediate: the old password stops and the user's sessions end).
"""

from __future__ import annotations

import json
import logging
import secrets

import pytest
from loan_manager.application.interfaces.identity import (
    InvalidCredentialsError,
    InvalidTokenError,
)
from loan_manager.infrastructure.auth import local_provider as lp
from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider

OWNER = "owner@finhive.local"
BOOKKEEPER = "bookkeeper@finhive.local"
DAY = 24 * 60 * 60


@pytest.fixture
def clock():
    class Clock:
        offset = 0.0

        def __call__(self):
            import time

            return time.time() + self.offset

    return Clock()


@pytest.fixture
def old():
    return secrets.token_urlsafe(16)


@pytest.fixture
def new():
    return "plank.ocean.velvet.tundra." + secrets.token_hex(4)


@pytest.fixture
def provider(tmp_path, ledger_sessions, old, clock):
    p = LocalIdentityProvider(tmp_path / "auth", ledger_sessions, now=clock)
    p.add_account(OWNER, secrets.token_urlsafe(16))
    p.add_account(BOOKKEEPER, old)
    return p


def _uid(provider) -> str:
    return provider.user_id_for(BOOKKEEPER)


def _accounts_text(provider) -> str:
    return provider.accounts_file.read_text(encoding="utf-8")


# ---- the user's own change (pending, Q136) ---------------------------------------------------


def test_a_new_password_is_pending_and_the_old_one_still_works(provider, old, new):
    provider.start_password_change(_uid(provider), old, new)
    assert provider.sign_in(BOOKKEEPER, old).access_token
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, new)  # not confirmed as saved yet


def test_a_saved_pending_password_becomes_current_at_its_first_sign_in(provider, old, new):
    uid = _uid(provider)
    provider.start_password_change(uid, old, new)
    assert provider.confirm_pending_saved(uid) is True

    assert provider.sign_in(BOOKKEEPER, new).access_token
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, old)
    assert provider.pending_expires_at(uid) is None  # promoted, nothing pending any more
    assert provider.sign_in(BOOKKEEPER, new).access_token  # and it keeps working


def test_a_completed_change_signs_out_the_users_other_sessions(provider, old, new):
    uid = _uid(provider)
    earlier = provider.sign_in(BOOKKEEPER, old)
    owners = provider.sign_in(OWNER, provider_password_of_owner(provider))
    provider.start_password_change(uid, old, new)
    provider.confirm_pending_saved(uid)

    current = provider.sign_in(BOOKKEEPER, new)

    with pytest.raises(InvalidTokenError):
        provider.verify(earlier.access_token)
    with pytest.raises(InvalidTokenError):
        provider.refresh(earlier.refresh_token)
    assert provider.verify(current.access_token).user_id == uid
    assert provider.verify(owners.access_token).email == OWNER  # other users are not touched


def provider_password_of_owner(provider) -> str:
    """The owner's password is random per test: reset it to a known one (immediate)."""
    known = secrets.token_urlsafe(16)
    provider.reset_password(provider.user_id_for(OWNER), known)
    return known


def test_a_pending_password_not_confirmed_in_24_hours_is_dropped_and_the_old_stays(
    provider, old, new, clock
):
    uid = _uid(provider)
    expires = provider.start_password_change(uid, old, new)
    assert expires == pytest.approx(clock() + DAY, abs=2)

    clock.offset = DAY + 1
    assert provider.confirm_pending_saved(uid) is False
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, new)
    assert provider.sign_in(BOOKKEEPER, old).access_token
    assert provider.pending_expires_at(uid) is None
    assert "pending" not in _accounts_text(provider)


def test_a_saved_pending_password_used_after_24_hours_is_refused(provider, old, new, clock):
    uid = _uid(provider)
    provider.start_password_change(uid, old, new)
    provider.confirm_pending_saved(uid)
    clock.offset = DAY + 1
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, new)
    assert provider.sign_in(BOOKKEEPER, old).access_token


def test_a_wrong_current_password_starts_nothing(provider, new):
    uid = _uid(provider)
    with pytest.raises(InvalidCredentialsError):
        provider.start_password_change(uid, "not-the-password-at-all", new)
    assert provider.pending_expires_at(uid) is None


def test_a_short_new_password_is_refused(provider, old):
    with pytest.raises(ValueError):
        provider.start_password_change(_uid(provider), old, "short")


def test_only_the_argon2_hash_of_the_pending_password_is_stored(provider, old, new):
    provider.start_password_change(_uid(provider), old, new)
    text = _accounts_text(provider)
    assert new not in text
    pending = next(a for a in json.loads(text)["accounts"] if a["email"] == BOOKKEEPER)["pending"]
    assert pending["password_hash"].startswith("$argon2id$")


def test_a_new_change_replaces_an_earlier_pending_one(provider, old, new):
    uid = _uid(provider)
    provider.start_password_change(uid, old, new)
    newer = "orbit.maple.cinder.quartz." + secrets.token_hex(4)
    provider.start_password_change(uid, old, newer)
    provider.confirm_pending_saved(uid)
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, new)
    assert provider.sign_in(BOOKKEEPER, newer).access_token


def test_a_failed_sign_in_costs_two_checks_whether_or_not_a_password_is_pending(
    provider, old, new, monkeypatch
):
    """Timing: a wrong password must not reveal whether a pending one exists."""
    calls: list[str] = []
    real = lp._hasher

    class Counting:
        def hash(self, password):
            return real.hash(password)

        def verify(self, hash_, password):
            calls.append("v")
            return real.verify(hash_, password)

    monkeypatch.setattr(lp, "_hasher", Counting())
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, "wrong-password-123")
    without = len(calls)
    provider.start_password_change(_uid(provider), old, new)
    provider.confirm_pending_saved(_uid(provider))
    calls.clear()
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, "wrong-password-123")
    with_pending = len(calls)
    calls.clear()
    with pytest.raises(InvalidCredentialsError):
        provider.sign_in("nobody@finhive.local", "wrong-password-123")
    assert without == with_pending == len(calls) == 2


# ---- the owner's reset (Q153) ----------------------------------------------------------------


def test_an_owner_reset_is_immediate_and_ends_the_users_sessions(provider, old, new):
    uid = _uid(provider)
    session = provider.sign_in(BOOKKEEPER, old)

    provider.reset_password(uid, new)

    with pytest.raises(InvalidCredentialsError):
        provider.sign_in(BOOKKEEPER, old)
    with pytest.raises(InvalidTokenError):
        provider.verify(session.access_token)
    with pytest.raises(InvalidTokenError):
        provider.refresh(session.refresh_token)
    assert provider.sign_in(BOOKKEEPER, new).access_token  # no pending step


def test_an_owner_reset_drops_a_pending_password(provider, old, new):
    uid = _uid(provider)
    provider.start_password_change(uid, old, "spare.lunar.basil.cobalt.zebra")
    provider.reset_password(uid, new)
    assert provider.pending_expires_at(uid) is None


def test_a_reset_of_an_unknown_user_is_a_lookup_error(provider, new):
    with pytest.raises(LookupError):
        provider.reset_password("no-such-user", new)


# ---- numbers and audit lines (Q150) ----------------------------------------------------------


def test_users_have_small_stable_numbers_in_account_order(provider):
    assert provider.user_number(provider.user_id_for(OWNER)) == 1
    assert provider.user_number(_uid(provider)) == 2
    assert provider.user_number("no-such-user") is None


def test_audit_lines_name_the_user_number_and_never_a_value(provider, old, new, caplog):
    uid = _uid(provider)
    caplog.set_level(logging.INFO)
    provider.start_password_change(uid, old, new)
    provider.confirm_pending_saved(uid)
    provider.sign_in(BOOKKEEPER, new)
    reset_to = secrets.token_urlsafe(16)
    provider.reset_password(uid, reset_to)

    messages = [r.getMessage() for r in caplog.records]
    assert "password changed by user 2" in messages
    assert "password reset for user 2 by owner" in messages
    logged = "\n".join(messages)
    for value in (old, new, reset_to, BOOKKEEPER, uid):
        assert value not in logged


def test_a_token_issued_before_session_numbers_still_verifies(provider, old):
    """Tokens signed by the previous build carry no session number: they stay valid until the
    first change for that user (the access token lives an hour)."""
    import jwt

    session = provider.sign_in(BOOKKEEPER, old)
    claims = jwt.decode(session.access_token, options={"verify_signature": False})
    claims.pop("sep", None)
    legacy = jwt.encode(claims, provider._signing_key(), algorithm="HS256")
    assert provider.verify(legacy).user_id == _uid(provider)
