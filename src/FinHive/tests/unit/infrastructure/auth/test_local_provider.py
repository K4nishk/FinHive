"""Local IdentityProvider (lane E, #73). OWASP API2 Broken Authentication."""

from __future__ import annotations

import hashlib
import json
import secrets
import stat
import sys
import threading

import jwt
import pytest
from finhive_app.application.interfaces.identity import (
    InvalidCredentialsError,
    InvalidTokenError,
    TokenExpiredError,
)
from finhive_app.infrastructure.auth import local_provider as lp
from finhive_app.infrastructure.auth.local_provider import LocalIdentityProvider
from finhive_app.infrastructure.auth.models import RefreshTokenModel
from sqlalchemy import select

EMAIL = "owner@finhive.local"


@pytest.fixture
def password():
    return secrets.token_urlsafe(16)  # generated per test, never a real one


@pytest.fixture
def clock():
    class Clock:
        offset = 0.0

        def __call__(self):
            import time

            return time.time() + self.offset

    return Clock()


@pytest.fixture
def provider(tmp_path, ledger_sessions, password, clock):
    p = LocalIdentityProvider(tmp_path / "auth", ledger_sessions, now=clock)
    p.add_account(EMAIL, password)
    return p


def test_sign_in_returns_tokens_that_verify(provider, password):
    tokens = provider.sign_in(EMAIL, password)
    identity = provider.verify(tokens.access_token)
    assert identity.email == EMAIL and identity.provider == "local"
    assert identity.user_id


def test_access_token_carries_supabase_shaped_claims(provider, password):
    tokens = provider.sign_in(EMAIL, password)
    claims = jwt.decode(tokens.access_token, options={"verify_signature": False})
    assert set(claims) >= {"sub", "email", "aud", "exp", "iat", "iss"}
    assert claims["aud"] == "authenticated" and claims["iss"] == "local"
    assert claims["exp"] - claims["iat"] == 60 * 60
    assert tokens.expires_at == claims["exp"]


def test_passwords_are_stored_as_argon2id_never_plaintext(provider, password):
    raw = provider.accounts_file.read_text()
    assert password not in raw
    assert json.loads(raw)["accounts"][0]["password_hash"].startswith("$argon2id$")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_signing_key_and_stores_are_owner_only(provider, password):
    provider.sign_in(EMAIL, password)
    for path in (provider._key_file, provider.accounts_file):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name


def test_unknown_email_and_wrong_password_look_identical(provider, password):
    with pytest.raises(InvalidCredentialsError) as unknown:
        provider.sign_in("nobody@finhive.local", password)
    with pytest.raises(InvalidCredentialsError) as wrong:
        provider.sign_in(EMAIL, password + "x")
    assert str(unknown.value) == str(wrong.value)
    assert type(unknown.value) is type(wrong.value)


def test_refresh_tokens_are_stored_hashed(provider, password):
    tokens = provider.sign_in(EMAIL, password)
    with provider._sessions() as session:
        rows = session.scalars(select(RefreshTokenModel)).all()
    assert rows and all(tokens.refresh_token not in repr(vars(r)) for r in rows)
    assert rows[0].token_hash == hashlib.sha256(tokens.refresh_token.encode()).hexdigest()


def test_missing_token_value_is_refused(provider):
    with pytest.raises(InvalidTokenError):
        provider.verify("")


def test_garbage_token_is_refused(provider):
    with pytest.raises(InvalidTokenError):
        provider.verify("not.a.jwt")


def test_tampered_token_is_refused(provider, password):
    token = provider.sign_in(EMAIL, password).access_token
    head, body, sig = token.split(".")
    flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
    with pytest.raises(InvalidTokenError):
        provider.verify(f"{head}.{body}.{flipped}")


def test_token_signed_with_another_key_is_refused(provider):
    forged = jwt.encode(
        {
            "sub": "x",
            "email": EMAIL,
            "aud": "authenticated",
            "iss": "local",
            "iat": 1,
            "exp": 4102444800,
        },
        secrets.token_bytes(32),
        algorithm="HS256",
    )
    with pytest.raises(InvalidTokenError):
        provider.verify(forged)


def test_unsigned_alg_none_token_is_refused(provider):
    forged = jwt.encode(
        {
            "sub": "x",
            "email": EMAIL,
            "aud": "authenticated",
            "iss": "local",
            "iat": 1,
            "exp": 4102444800,
        },
        key=None,
        algorithm="none",
    )
    with pytest.raises(InvalidTokenError):
        provider.verify(forged)


def test_wrong_audience_is_refused(provider):
    key = provider._signing_key()
    token = jwt.encode(
        {
            "sub": "x",
            "email": EMAIL,
            "aud": "someone-else",
            "iss": "local",
            "iat": 1,
            "exp": 4102444800,
        },
        key,
        algorithm="HS256",
    )
    with pytest.raises(InvalidTokenError):
        provider.verify(token)


def test_wrong_issuer_is_refused(provider):
    key = provider._signing_key()
    token = jwt.encode(
        {
            "sub": "x",
            "email": EMAIL,
            "aud": "authenticated",
            "iss": "elsewhere",
            "iat": 1,
            "exp": 4102444800,
        },
        key,
        algorithm="HS256",
    )
    with pytest.raises(InvalidTokenError):
        provider.verify(token)


def test_expired_token_is_refused_with_token_expired(provider, password, clock):
    token = provider.sign_in(EMAIL, password).access_token
    clock.offset = lp.ACCESS_TTL_S + 5
    with pytest.raises(TokenExpiredError):
        provider.verify(token)


def test_refresh_rotates_and_new_access_token_verifies(provider, password):
    first = provider.sign_in(EMAIL, password)
    second = provider.refresh(first.refresh_token)
    assert second.refresh_token != first.refresh_token
    assert provider.verify(second.access_token).email == EMAIL


def test_refresh_token_is_single_use(provider, password, clock):
    first = provider.sign_in(EMAIL, password)
    provider.refresh(first.refresh_token)
    clock.offset = lp.REUSE_GRACE_S + 1
    with pytest.raises(InvalidTokenError):
        provider.refresh(first.refresh_token)


def test_refresh_reuse_also_ends_the_newer_session(provider, password, clock):
    first = provider.sign_in(EMAIL, password)
    second = provider.refresh(first.refresh_token)
    clock.offset = lp.REUSE_GRACE_S + 1
    with pytest.raises(InvalidTokenError):
        provider.refresh(first.refresh_token)  # replay of a rotated token, past the grace
    with pytest.raises(InvalidTokenError):
        provider.refresh(second.refresh_token)


def test_unknown_refresh_token_is_refused(provider):
    with pytest.raises(InvalidTokenError):
        provider.refresh("made-up")


def test_expired_refresh_token_is_refused(provider, password, clock):
    tokens = provider.sign_in(EMAIL, password)
    clock.offset = lp.REFRESH_TTL_S + 5
    with pytest.raises(InvalidTokenError):
        provider.refresh(tokens.refresh_token)


def test_sign_out_kills_the_refresh_token(provider, password):
    tokens = provider.sign_in(EMAIL, password)
    provider.sign_out(tokens.refresh_token)
    with pytest.raises(InvalidTokenError):
        provider.refresh(tokens.refresh_token)


def test_duplicate_email_is_refused(provider, password):
    with pytest.raises(ValueError):
        provider.add_account(EMAIL.upper(), password)


def test_signing_key_is_stable_across_instances(tmp_path, ledger_sessions, provider, password):
    token = provider.sign_in(EMAIL, password).access_token
    again = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    assert again.verify(token).email == EMAIL


def test_reuse_within_the_grace_window_gets_a_fresh_pair_not_a_revoke(provider, password, clock):
    first = provider.sign_in(EMAIL, password)
    second = provider.refresh(first.refresh_token)
    clock.offset = 3
    again = provider.refresh(first.refresh_token)  # a raced second request
    assert again.refresh_token not in (first.refresh_token, second.refresh_token)
    assert provider.refresh(second.refresh_token).refresh_token  # nobody was signed out


def test_grace_is_measured_from_the_first_use_only(provider, password, clock):
    """The UPDATE ... WHERE used_at IS NULL is what keeps a late reuse from extending the grace."""
    first = provider.sign_in(EMAIL, password)
    provider.refresh(first.refresh_token)
    clock.offset = lp.REUSE_GRACE_S - 2
    provider.refresh(first.refresh_token)  # inside the grace
    clock.offset = lp.REUSE_GRACE_S + 2
    with pytest.raises(InvalidTokenError):
        provider.refresh(first.refresh_token)


def test_concurrent_refreshes_of_one_token_sign_nobody_out(provider, password):
    first = provider.sign_in(EMAIL, password)
    results, errors = [], []

    def go():
        try:
            results.append(provider.refresh(first.refresh_token))
        except Exception as exc:  # noqa: BLE001 - the test reports the type
            errors.append(type(exc).__name__)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(results) == 8
    assert len({r.refresh_token for r in results}) == 8
    assert provider.refresh(results[0].refresh_token).refresh_token


def test_first_use_signing_key_creation_survives_concurrent_callers(
    tmp_path, ledger_sessions, password
):
    """verify racing sign_in on a fresh install used to 500 (FileNotFoundError)."""
    p = LocalIdentityProvider(tmp_path / "fresh" / "auth", ledger_sessions)
    p.add_account(EMAIL, password)
    token = p.sign_in(EMAIL, password).access_token
    fresh = LocalIdentityProvider(tmp_path / "fresh2" / "auth", ledger_sessions)
    keys, errors = [], []

    def go():
        try:
            keys.append(fresh._signing_key())
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc).__name__)

    threads = [threading.Thread(target=go) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(set(keys)) == 1
    assert p.verify(token).email == EMAIL


def test_key_creation_never_overwrites_an_existing_key(tmp_path, ledger_sessions):
    a = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    key = a._signing_key()
    b = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    assert b._signing_key() == key


@pytest.mark.parametrize("content", ["", "not-hex", "ab"])
def test_a_corrupt_key_file_is_a_401_not_a_crash(tmp_path, ledger_sessions, content):
    auth = tmp_path / "auth"
    auth.mkdir()
    (auth / "signing.key").write_text(content)
    with pytest.raises(InvalidTokenError):
        LocalIdentityProvider(auth, ledger_sessions).verify("a.b.c")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_auth_folder_is_owner_only(provider):
    assert stat.S_IMODE(provider._dir.stat().st_mode) == 0o700


@pytest.mark.parametrize("bad", ["", "short", "x" * 11])
def test_add_account_enforces_the_password_policy(provider, bad):
    with pytest.raises(ValueError):
        provider.add_account("new@finhive.local", bad)
    assert provider._find("new@finhive.local") is None


NEW_PASSWORD = "made-up.new.password.words"  # noqa: S105 - made up

ENDS_THE_SESSIONS = {
    "reset": lambda p, user_id: p.reset_password(user_id, NEW_PASSWORD),
    "off": lambda p, user_id: [p.set_switched_off(user_id, off) for off in (True, False)],
    "key": lambda p, user_id: p.rotate_signing_key(),
}


@pytest.mark.parametrize("ends", ENDS_THE_SESSIONS)
@pytest.mark.parametrize("how", ["sign_in", "refresh"])
def test_a_session_that_races_a_reset_does_not_outlive_it(
    provider, password, ledger_sessions, monkeypatch, how, ends
):
    """The old password (or a stolen refresh token) is checked, THEN the owner resets, THEN the
    new refresh token is stored: the reset had already deleted the others, so this one lived on
    for 30 days."""
    user_id, first = provider.user_id_for(EMAIL), provider.sign_in(EMAIL, password)
    issue = provider._issue

    def late(session, account):
        ENDS_THE_SESSIONS[ends](provider, user_id)
        return issue(session, account)

    monkeypatch.setattr(provider, "_issue", late)
    # A key rotation before the token is made is no race: the new key signs it. So rotate after.
    if ends == "key":
        monkeypatch.setattr(provider, "_issue", issue)
        encode = lp.jwt.encode

        def then_rotate(*args, **kwargs):
            token = encode(*args, **kwargs)
            provider.rotate_signing_key()
            return token

        monkeypatch.setattr(lp.jwt, "encode", then_rotate)
    with pytest.raises((InvalidCredentialsError, InvalidTokenError)):
        provider.sign_in(EMAIL, password) if how == "sign_in" else provider.refresh(
            first.refresh_token
        )
    session = ledger_sessions()
    try:
        assert session.scalars(select(RefreshTokenModel)).all() == []
    finally:
        session.close()
