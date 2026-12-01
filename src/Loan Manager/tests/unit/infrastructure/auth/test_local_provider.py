"""Local IdentityProvider (lane E, #73). OWASP API2 Broken Authentication."""

from __future__ import annotations

import json
import secrets
import stat

import jwt
import pytest
from loan_manager.application.interfaces.identity import (
    InvalidCredentialsError,
    InvalidTokenError,
    TokenExpiredError,
)
from loan_manager.infrastructure.auth import local_provider as lp
from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider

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
def provider(tmp_path, password, clock):
    p = LocalIdentityProvider(tmp_path / "auth", now=clock)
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


def test_signing_key_and_stores_are_owner_only(provider, password):
    provider.sign_in(EMAIL, password)
    for path in (provider._key_file, provider.accounts_file, provider._refresh_file):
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
    assert tokens.refresh_token not in provider._refresh_file.read_text()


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


def test_refresh_token_is_single_use(provider, password):
    first = provider.sign_in(EMAIL, password)
    provider.refresh(first.refresh_token)
    with pytest.raises(InvalidTokenError):
        provider.refresh(first.refresh_token)


def test_refresh_reuse_also_ends_the_newer_session(provider, password):
    first = provider.sign_in(EMAIL, password)
    second = provider.refresh(first.refresh_token)
    with pytest.raises(InvalidTokenError):
        provider.refresh(first.refresh_token)  # replay of a rotated token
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


def test_signing_key_is_stable_across_instances(tmp_path, provider, password):
    token = provider.sign_in(EMAIL, password).access_token
    again = LocalIdentityProvider(tmp_path / "auth")
    assert again.verify(token).email == EMAIL
