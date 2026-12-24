"""Supabase IdentityProvider over httpx.MockTransport (no network). OWASP API2."""

from __future__ import annotations

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from finhive_app.application.interfaces.identity import (
    InvalidCredentialsError,
    InvalidTokenError,
    SignInServiceError,
    TokenExpiredError,
)
from finhive_app.infrastructure.auth.settings import (
    AuthConfigError,
    AuthSettings,
    SupabaseSettings,
    build_identity_provider,
    load_auth_settings,
)
from finhive_app.infrastructure.auth.supabase_provider import SupabaseIdentityProvider

URL = "https://example-project.supabase.test"
ISS = f"{URL}/auth/v1"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks(private=KEY, kid="k1"):
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update(kid=kid, alg="RS256", use="sig")
    return {"keys": [jwk]}


def _token(private=KEY, kid="k1", **over):
    claims = {
        "sub": "user-1",
        "email": "a@b.test",
        "aud": "authenticated",
        "iss": ISS,
        "iat": int(time.time()),
        "exp": int(time.time()) + 600,
        "role": "authenticated",
    }
    claims.update(over)
    return jwt.encode(claims, private, algorithm="RS256", headers={"kid": kid})


class _Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


def _provider(handler, now=None):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    kwargs = {"now": now} if now else {}
    return SupabaseIdentityProvider(URL, "anon-test-key", client=client, **kwargs)


def _jwks_handler(jwks):
    def handler(request):
        assert request.url.path.endswith("/.well-known/jwks.json")
        return httpx.Response(200, json=jwks)

    return handler


def test_sign_in_posts_password_grant_and_maps_tokens():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        seen["apikey"] = request.headers["apikey"]
        return httpx.Response(
            200, json={"access_token": "A", "refresh_token": "R", "expires_at": 1234567890}
        )

    tokens = _provider(handler).sign_in("a@b.test", "pw")
    assert "grant_type=password" in seen["url"] and seen["apikey"] == "anon-test-key"
    assert seen["body"] == {"email": "a@b.test", "password": "pw"}
    assert (tokens.access_token, tokens.refresh_token, tokens.expires_at) == ("A", "R", 1234567890)


def test_sign_in_refusal_is_invalid_credentials():
    with pytest.raises(InvalidCredentialsError):
        _provider(lambda r: httpx.Response(400, json={"error": "invalid_grant"})).sign_in("a", "b")


def test_refresh_uses_refresh_grant_and_refusal_is_invalid_token():
    seen = {}

    def ok(request):
        seen["url"] = str(request.url)
        return httpx.Response(
            200, json={"access_token": "A", "refresh_token": "R", "expires_in": 60}
        )

    _provider(ok).refresh("old")
    assert "grant_type=refresh_token" in seen["url"]
    with pytest.raises(InvalidTokenError):
        _provider(lambda r: httpx.Response(400, json={"error_code": "session_not_found"})).refresh(
            "old"
        )


@pytest.mark.parametrize(
    "code", ["email_provider_disabled", "captcha_failed", "hook_timeout", "validation_failed"]
)
def test_a_mistake_in_the_project_is_an_outage_not_a_wrong_password(code):
    about_the_person = code == "validation_failed"
    with pytest.raises(InvalidCredentialsError if about_the_person else SignInServiceError):
        _provider(lambda r: httpx.Response(422, json={"error_code": code})).sign_in("a", "b")


@pytest.mark.parametrize("status", [400, 403, 422])
def test_a_refusal_that_is_not_supabases_own_is_an_outage(status):
    """A proxy or a firewall in between: its 403 page says nothing about the password."""
    for body in ({"text": "blocked"}, {"json": {"message": "blocked"}}, {"json": ["x"]}):
        provider = _provider(lambda r, body=body: httpx.Response(status, **body))
        with pytest.raises(SignInServiceError):
            provider.sign_in("a", "b")
        with pytest.raises(SignInServiceError):
            provider.refresh("old")


def _down(request):
    raise httpx.ConnectError("down")


@pytest.mark.parametrize(
    "handler",
    [
        _down,
        lambda r: httpx.Response(429, json={"error_code": "over_request_rate_limit"}),
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(302, headers={"location": "https://x.test"}),
        lambda r: httpx.Response(401, json={"message": "Invalid API key"}),
        lambda r: httpx.Response(200, json={"nope": 1}),
        lambda r: httpx.Response(200, text="<html>"),
        lambda r: httpx.Response(200, json=["x"]),
    ],
)
def test_an_outage_is_neither_a_wrong_password_nor_an_ended_session(handler):
    with pytest.raises(SignInServiceError):
        _provider(handler).sign_in("a", "b")
    with pytest.raises(SignInServiceError):
        _provider(handler).refresh("old")


def test_verify_accepts_a_good_token_and_ignores_role_claim():
    identity = _provider(_jwks_handler(_jwks())).verify(_token(role="service_role"))
    assert (identity.user_id, identity.email, identity.provider) == (
        "user-1",
        "a@b.test",
        "supabase",
    )
    assert not hasattr(identity, "role")


def test_verify_refuses_a_token_signed_by_another_key():
    with pytest.raises(InvalidTokenError):
        _provider(_jwks_handler(_jwks())).verify(_token(private=OTHER))


def test_verify_refuses_expired_wrong_audience_and_wrong_issuer():
    p = _provider(_jwks_handler(_jwks()))
    with pytest.raises(TokenExpiredError):
        p.verify(_token(exp=int(time.time()) - 120))
    with pytest.raises(InvalidTokenError):
        p.verify(_token(aud="other"))
    with pytest.raises(InvalidTokenError):
        p.verify(_token(iss="https://evil.test/auth/v1"))


def test_verify_refuses_hs256_confusion_and_garbage():
    p = _provider(_jwks_handler(_jwks()))
    forged = jwt.encode(
        {
            "sub": "x",
            "email": "a@b.test",
            "aud": "authenticated",
            "iss": ISS,
            "exp": int(time.time()) + 60,
        },
        "secret-secret-secret-secret-secret!",
        algorithm="HS256",
        headers={"kid": "k1"},
    )
    with pytest.raises(InvalidTokenError):
        p.verify(forged)
    with pytest.raises(InvalidTokenError):
        p.verify("garbage")


def test_random_key_ids_cost_one_fetch_not_one_each():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json=_jwks())

    p = _provider(handler, _Clock())
    for i in range(50):
        with pytest.raises(InvalidTokenError):
            p.verify(_token(kid=f"random-{i}"))
    assert len(calls) == 1


def test_rotated_key_is_picked_up_after_the_minimum_refetch_gap():
    clock = _Clock()
    state = {"jwks": _jwks(kid="old")}
    p = _provider(lambda r: httpx.Response(200, json=state["jwks"]), clock)
    p.verify(_token(kid="old"))
    state["jwks"] = _jwks(kid="new")
    clock.t += 61
    assert p.verify(_token(kid="new")).user_id == "user-1"


def test_a_key_removed_upstream_stops_being_trusted_after_ten_minutes():
    clock = _Clock()
    state = {"jwks": _jwks(kid="old")}
    p = _provider(lambda r: httpx.Response(200, json=state["jwks"]), clock)
    p.verify(_token(kid="old"))
    state["jwks"] = {"keys": []}
    clock.t += 599
    p.verify(_token(kid="old"))  # still cached
    clock.t += 2
    with pytest.raises(InvalidTokenError):
        p.verify(_token(kid="old"))


def test_algorithm_key_mismatch_is_a_401_not_a_crash():
    """An ES256 token naming an RSA key used to raise TypeError (a 500)."""
    from cryptography.hazmat.primitives.asymmetric import ec

    ec_key = ec.generate_private_key(ec.SECP256R1())
    forged = jwt.encode(
        {
            "sub": "x",
            "email": "a@b.test",
            "aud": "authenticated",
            "iss": ISS,
            "exp": int(time.time()) + 60,
        },
        ec_key,
        algorithm="ES256",
        headers={"kid": "k1"},
    )
    with pytest.raises(InvalidTokenError):
        _provider(_jwks_handler(_jwks())).verify(forged)


def test_a_small_clock_skew_is_allowed():
    ahead = int(time.time()) + 2
    assert _provider(_jwks_handler(_jwks())).verify(_token(iat=ahead)).user_id == "user-1"


def test_jwks_failure_is_an_outage_not_a_bad_token():
    with pytest.raises(SignInServiceError):
        _provider(lambda r: httpx.Response(500)).verify(_token())


def test_a_key_outage_costs_one_call_in_five_seconds_not_one_for_each_request():
    """Each call can hold a worker thread for 10 s, and anybody can send a made-up token."""
    calls, clock, down = [], _Clock(), [True]

    def handler(request):
        calls.append(1)
        return httpx.Response(503) if down[0] else httpx.Response(200, json=_jwks())

    provider = _provider(handler, now=clock)
    for _ in range(10):
        with pytest.raises(SignInServiceError):
            provider.verify(_token())
    assert len(calls) == 1
    down[0] = False
    clock.t += 5
    assert provider.verify(_token()).user_id == "user-1"


def test_sign_out_refreshes_then_logs_the_new_session_out():
    seen = []

    def handler(request):
        seen.append(
            (
                request.url.path,
                request.url.params.get("scope"),
                request.headers.get("authorization"),
            )
        )
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200, json={"access_token": "NEW", "refresh_token": "R2", "expires_in": 60}
            )
        return httpx.Response(204)

    _provider(handler).sign_out("R1")
    assert seen[-1] == ("/auth/v1/logout", "local", "Bearer NEW")


def test_sign_out_survives_a_refused_refresh_and_an_outage():
    assert _provider(lambda r: httpx.Response(400)).sign_out("r") is None

    def boom(request):
        raise httpx.ConnectError("down")

    assert _provider(boom).sign_out("r") is None


def test_settings_default_to_local_and_load_block(tmp_path):
    assert load_auth_settings(tmp_path / "missing.json").provider == "local"
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"auth": {"provider": "supabase", "supabase": {"url": URL}}}))
    loaded = load_auth_settings(f)
    assert loaded.provider == "supabase" and loaded.supabase.anon_key_env == "SUPABASE_ANON_KEY"


def test_factory_builds_each_provider_and_refuses_bad_config(tmp_path):
    local = build_identity_provider(AuthSettings(), tmp_path, session_factory=lambda: None)
    assert local.name == "local"
    with pytest.raises(AuthConfigError):
        build_identity_provider(AuthSettings(), tmp_path)
    sb = AuthSettings(provider="supabase", supabase=SupabaseSettings(url=URL))
    assert build_identity_provider(sb, tmp_path, env={"SUPABASE_ANON_KEY": "k"}).name == "supabase"
    with pytest.raises(AuthConfigError):
        build_identity_provider(sb, tmp_path, env={})
    with pytest.raises(AuthConfigError):
        build_identity_provider(AuthSettings(provider="supabase"), tmp_path, env={})
    with pytest.raises(AuthConfigError):
        build_identity_provider(AuthSettings(provider="ldap"), tmp_path)


@pytest.mark.parametrize(
    ("iat", "expected"), [(1_700_000_000, 1_700_000_000), (1_700_000_000.9, 1_700_000_000)]
)
def test_verify_says_when_the_token_was_issued(iat, expected):
    issued = _provider(_jwks_handler(_jwks())).verify(_token(iat=iat)).issued_at
    assert issued == expected and type(issued) is int


@pytest.mark.parametrize("iat", ["1700000000", True])
def test_an_issue_time_that_is_no_number_is_not_believed(iat):
    assert _provider(_jwks_handler(_jwks())).verify(_token(iat=iat)).issued_at is None


def test_a_token_with_no_issue_time_says_none():
    claims = {
        "sub": "user-1", "email": "a@b.test", "aud": "authenticated", "iss": ISS,
        "exp": int(time.time()) + 600,
    }
    token = jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})
    assert _provider(_jwks_handler(_jwks())).verify(token).issued_at is None
