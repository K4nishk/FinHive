"""OWASP API Security Top 10 (2023) against the FastAPI app (ARB D-19 item 23, lane K).

The app today has two routes: GET /api/me and GET /api/admin/health. Routes for
securities, imports, approvals and the agent arrive in waves 2 and 3. So most tests
here come in two parts:

* a check on the real app and the real Container (temp data dir, TestClient);
* a self-test that runs the same guard on a deliberately bad probe route and
  expects it to be flagged, which proves the guard will fail the day a real route
  appears without its control.

Gaps the tests find are strict xfails named `test_gap_...`: they stay green while the gap is
open and turn red the day it is closed, so the xfail gets removed with the fix. The five found
by lane K were closed by lane P (wave 2): they are plain tests now, in the API8 block.
"""

import contextlib
import inspect
import json
import os
import re
import socket
import threading
import time
from pathlib import Path
from typing import Annotated

import anyio.from_thread
import finhive_app.api.app as api_app
import httpx
import jwt
import pytest
from fastapi import APIRouter, Depends, Header, Query
from fastapi.testclient import TestClient
from finhive_app.application.interfaces.identity import (
    IdentityError,
    Principal,
    Role,
)
from finhive_app.infrastructure.auth.supabase_provider import SupabaseIdentityProvider
from finhive_app.infrastructure.llm.openai_compat_client import OpenAICompatClient
from finhive_app.infrastructure.llm.settings import LLMSettings
from pydantic import BaseModel

from tests.security import api_guards as g
from tests.security.coverage_table import REPO_ROOT

SNAPSHOT = Path(__file__).resolve().parents[1] / "api" / "openapi.json"
PROBE = "/api/_probe"


def _real_app(stack):
    return stack.client(*g.extra_routers_from_package()).app


def _probe(build):
    router = APIRouter(prefix=PROBE)
    build(router)
    return router


def _principal(role: Role):
    return Annotated[Principal, Depends(api_app.require_role(role))]


def _protected_routes(app):
    return [
        (m, r.path_format) for r in g.api_routes(app) if g.has_principal(r) for m in g.methods_of(r)
    ]


def _send(client, method: str, path: str, headers=None):
    return client.request(
        method, g.fill_path(path), headers=headers, json={} if method != "GET" else None
    )


# =========================================================================== API1


def test_no_route_takes_an_org_or_user_id_that_could_override_the_principal(stack):
    assert g.identity_override_violations(_real_app(stack)) == []


def test_the_guard_flags_a_route_with_an_org_id_and_no_principal(stack):
    class Body(BaseModel):
        org_id: str

    def build(router: APIRouter):
        @router.get("/orgs/{org_id}/securities")
        def no_principal(org_id: str) -> dict:
            return {}

        @router.get("/by-query")
        def by_query(user_id: str, p: _principal(Role.VIEWER)) -> dict:
            return {}

        @router.post("/by-body")
        def by_body(body: Body, p: _principal(Role.VIEWER)) -> dict:
            return {}

        @router.get("/orgs/{org_id}/safe")
        def with_principal(org_id: str, p: _principal(Role.VIEWER)) -> dict:
            return {}

    found = g.identity_override_violations(stack.client(_probe(build)).app)
    text = "\n".join(found)
    assert "/orgs/{org_id}/securities: path id 'org_id' but no principal dependency" in text
    assert "query field 'user_id'" in text
    assert "body field 'org_id'" in text
    assert "/orgs/{org_id}/safe" not in text  # a path id behind the principal is allowed


SPOOF_HEADERS = {
    "X-Org-Id": "org-b",
    "X-Org": "org-b",
    "X-Organisation": "org-b",
    "X-Organization-Id": "org-b",
    "X-Tenant": "org-b",
    "X-Tenant-Id": "org-b",
    "X-Acting-Org": "org-b",
    "X-Acting-User": "{other}",
    "X-Impersonate": "{other}",
    "X-User-Id": "{other}",
    "X-Role": "owner",
    "X-User-Role": "owner",
    "X-Forwarded-User": "{other}",
    "X-Forwarded-Email": "outsider@finhive.local",
    "Remote-User": "{other}",
    "X-Auth-Request-User": "{other}",
}
SPOOF_PARAMS = {
    "org_id": "org-b",
    "orgId": "org-b",
    "organisation": "org-b",
    "tenant_id": "org-b",
    "tenantId": "org-b",
    "user_id": "{other}",
    "userId": "{other}",
    "role": "owner",
    "acting_org": "org-b",
    "as_user": "{other}",
    "owner_id": "{other}",
}


def _identity_neutral_violations(stack, *routers) -> list[str]:
    """Every protected GET route answers the same with or without org, user and role
    spoofed in headers and query parameters (any spelling). A route that reads
    `request.headers['x-tenant-id']` or an undeclared query field is caught here even
    though the OpenAPI document does not list it."""
    client = stack.client(*routers)
    other = stack.ids["outsider"]
    headers = {k: v.format(other=other) for k, v in SPOOF_HEADERS.items()}
    params = {k: v.format(other=other) for k, v in SPOOF_PARAMS.items()}
    problems = []
    for route in g.api_routes(client.app):
        if (
            "GET" not in g.methods_of(route)
            or "{" in route.path_format
            or not g.has_principal(route)
        ):
            continue
        base = client.get(route.path_format, headers=stack.auth(Role.VIEWER))
        spoofed = client.get(
            route.path_format, params=params, headers={**stack.auth(Role.VIEWER), **headers}
        )
        # The bytes, not `.json()`: the export (W-I) answers a CSV file, not JSON.
        if (base.status_code, base.content) != (spoofed.status_code, spoofed.content):
            problems.append(f"GET {route.path_format}: the answer changes with spoofed identity")
    return problems


def test_org_user_and_role_in_the_request_never_change_who_the_caller_is(stack):
    """A viewer in org A asks as the owner of org B in every channel a request has."""
    assert _identity_neutral_violations(stack, *g.extra_routers_from_package()) == []
    response = stack.client().get(
        "/api/me",
        params={"org_id": "org-b", "role": "owner"},
        headers={**stack.auth(Role.VIEWER), "X-Tenant-Id": "org-b", "X-Acting-Org": "org-b"},
    )
    body = response.json()
    assert (body["org_id"], body["user_id"], body["role"]) == (
        "org-a",
        stack.ids[Role.VIEWER],
        "viewer",
    )
    assert "Org B" not in response.text


def test_nested_and_free_form_bodies_cannot_smuggle_an_identity(stack):
    class Inner(BaseModel):
        org_id: str

    class Outer(BaseModel):
        title: str
        meta: list[Inner]

    class Tenanted(BaseModel):
        acting_Org: str  # noqa: N815

    def build(router: APIRouter):
        @router.post("/nested")
        def nested(body: Outer, p: _principal(Role.VIEWER)) -> dict:
            return {}

        @router.post("/dict")
        def free(body: dict, p: _principal(Role.VIEWER)) -> dict:
            return {}

        @router.post("/typed-dict")
        def typed(body: dict[str, int], p: _principal(Role.VIEWER)) -> dict:
            return {}

        @router.post("/camel")
        def camel(body: Tenanted, p: _principal(Role.VIEWER)) -> dict:
            return {}

        @router.get("/hdr")
        def hdr(p: _principal(Role.VIEWER), x_tenant: str = Header("")) -> dict:
            return {}

        @router.get("/hdr2")
        def hdr2(p: _principal(Role.VIEWER), x_acting_org: str = Header("")) -> dict:
            return {}

        @router.get("/q")
        def q(p: _principal(Role.VIEWER), orgId: str = "") -> dict:  # noqa: N803
            return {}

    found = "\n".join(g.identity_override_violations(stack.client(_probe(build)).app))
    assert "POST /api/_probe/nested: body field 'org_id'" in found
    assert "POST /api/_probe/dict: the body is a free-form object" in found
    assert "POST /api/_probe/typed-dict: the body is a free-form object" in found
    assert "POST /api/_probe/camel: body field 'acting_Org'" in found
    assert "GET /api/_probe/hdr: header field 'x-tenant'" in found
    assert "GET /api/_probe/hdr2: header field 'x-acting-org'" in found
    assert "GET /api/_probe/q: query field 'orgId'" in found


def test_the_api_package_names_no_identity_header(stack):
    """A route can read `request.headers` without declaring the header, so the OpenAPI
    document would not list it; any header-like string constant that names an org, a
    tenant or a user must be reviewed here."""
    import ast

    header_like = re.compile(r"^(x-|remote-|forwarded)[\w-]+$", re.I)
    found = []
    for path in g.python_files(g.API_DIR):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                value = node.value
                if header_like.match(value) and g.IDENTITY_FIELD.search(g.norm(value)):
                    found.append(f"{path.name}:{node.lineno}: {value}")
    assert found == []
    assert header_like.match("X-Acting-Org") and g.IDENTITY_FIELD.search(g.norm("X-Acting-Org"))


def test_the_identity_neutral_guard_flags_a_route_that_reads_a_spoofed_header(stack):
    from fastapi import Request

    def build(router: APIRouter):
        @router.get("/whoami")
        def whoami(request: Request, p: _principal(Role.VIEWER)) -> dict:
            return {"org": request.headers.get("x-acting-org", p.org_id)}

        @router.get("/by-query")
        def by_query(request: Request, p: _principal(Role.VIEWER)) -> dict:
            return {"org": request.query_params.get("tenantId", p.org_id)}

    found = "\n".join(_identity_neutral_violations(stack, _probe(build)))
    assert "GET /api/_probe/whoami" in found and "GET /api/_probe/by-query" in found


def _minimal_body(route) -> dict:
    """The smallest body that passes the route's validation: every required text field as "x"
    (W-ACCT fix cycle, Q182: the owner's reset needs `current_password`, so `{}` met 422 before
    the route could refuse another org's id). A route with no body model gets `{}`."""
    field = getattr(route, "body_field", None)
    model = getattr(getattr(field, "field_info", None), "annotation", None)
    fields = getattr(model, "model_fields", {}) if isinstance(model, type) else {}
    return {name: "x" for name, f in fields.items() if f.is_required() and f.annotation is str}


def _path_id_violations(stack, *routers) -> list[str]:
    """Behavioural half of API1. A route whose path holds an org or user id (any spelling)
    must not answer 200 when org B's owner asks for org A's id, even though the route
    sits behind the principal: the guard that checks the dependency alone passes a route
    that trusts the path."""
    client = stack.client(*routers)
    headers = stack.auth("outsider")
    problems = []
    for route in g.api_routes(client.app):
        for name in re.findall(r"\{([^}:]+)(?::[^}]*)?\}", route.path_format):
            n = g.norm(name)
            if not g.IDENTITY_FIELD.search(n):
                continue
            who = any(w in n for w in ("user", "owner", "member", "account", "principal"))
            value = stack.ids[Role.OWNER] if who else "org-a"
            path = g.fill_path(
                re.sub(r"\{" + re.escape(name) + r"(:[^}]*)?\}", value, route.path_format)
            )
            for method in g.methods_of(route):
                got = client.request(
                    method, path, headers=headers,
                    json=_minimal_body(route) if method != "GET" else None,
                )
                if got.status_code not in {401, 403, 404}:
                    problems.append(
                        f"{method} {route.path_format}: org B's owner got {got.status_code} "
                        f"for {name}={value}"
                    )
    return problems


def test_a_route_with_an_org_or_user_id_refuses_another_orgs_id(stack):
    """Vacuous today (no route has an id in its path); it bites the day a wave 2-3 router
    adds one. The probe test below proves it does catch a route that trusts the path."""
    assert _path_id_violations(stack, *g.extra_routers_from_package()) == []


def test_the_path_id_guard_flags_a_route_that_trusts_the_path_org(stack):
    from fastapi import HTTPException

    def build(router: APIRouter):
        @router.get("/orgs/{org_id}/securities")
        def trusting(org_id: str, p: _principal(Role.VIEWER)) -> dict:
            return {"org": org_id, "securities": []}  # behind the principal, but uses the path org

        @router.get("/tenants/{tenantId}/securities")
        def trusting_camel(tenantId: str, p: _principal(Role.VIEWER)) -> dict:  # noqa: N803
            return {"org": tenantId}

        @router.get("/safe/orgs/{org_id}/securities")
        def safe(org_id: str, p: _principal(Role.VIEWER)) -> dict:
            if org_id != p.org_id:
                raise HTTPException(status_code=404)
            return {"org": p.org_id}

    found = "\n".join(_path_id_violations(stack, _probe(build)))
    assert "/orgs/{org_id}/securities: org B's owner got 200" in found
    assert "/tenants/{tenantId}/securities: org B's owner got 200" in found
    assert "/safe/" not in found


# =========================================================================== API2


def _bad_tokens(stack) -> dict[str, dict[str, str]]:
    wrong_key = jwt.encode(
        {"sub": "x", "email": "x", "aud": "authenticated", "iss": "local", "exp": 4102444800},
        "k" * 40,
        algorithm="HS256",
    )
    none_alg = jwt.encode(
        {
            "sub": stack.ids[Role.OWNER],
            "email": "x",
            "aud": "authenticated",
            "iss": "local",
            "exp": 4102444800,
        },
        None,
        algorithm="none",
    )
    bearer = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731
    return {
        "missing": {},
        "basic scheme": {"Authorization": "Basic b3duZXI6cGFzcw=="},
        "no token": {"Authorization": "Bearer"},
        "blank token": {"Authorization": "Bearer  "},
        "not a jwt": bearer("not-a-jwt"),
        "three dots": bearer("a.b.c"),
        "very long": bearer("A" * 20000),
        "expired": bearer(stack.forged(exp=2)),
        "wrong audience": bearer(stack.forged(aud="other")),
        "wrong issuer": bearer(stack.forged(iss="evil")),
        "no expiry": bearer(
            jwt.encode(
                {"sub": "x", "aud": "authenticated", "iss": "local"},
                stack.provider._signing_key(),
                algorithm="HS256",
            )
        ),
        "signed with another key": bearer(wrong_key),
        "alg none": bearer(none_alg),
    }


def test_every_protected_route_refuses_a_missing_malformed_expired_or_wrong_audience_token(
    stack, monkeypatch
):
    # 13 bad tokens times every write route passes the per-client body-request limit (120 a
    # minute, counted across routes) once wave 3 stacks its write lanes, and a 429 would hide
    # the 401 this test is about. The limit has its own burst test (API4), so lift it here.
    monkeypatch.setattr("finhive_app.api.middleware.MAX_BODY_REQUESTS", 10_000)
    client = stack.client(*g.extra_routers_from_package())
    routes = _protected_routes(client.app)
    assert ("GET", "/api/me") in routes
    for label, headers in _bad_tokens(stack).items():
        for method, path in routes:
            got = _send(client, method, path, headers)
            where = f"{label}: {method} {path}"
            assert got.status_code == 401, where
            assert got.headers["content-type"].startswith("application/problem+json"), where
            body = got.json()
            assert body["status"] == 401, where
            assert body["code"] in {"invalid_token", "token_expired"}, where
            token = headers.get("Authorization", "").split(" ")[-1]
            assert len(token) < 30 or token not in got.text, f"{where}: token echoed"
    expired = stack.client().get(
        "/api/me", headers={"Authorization": f"Bearer {stack.forged(exp=2)}"}
    )
    assert expired.json()["code"] == "token_expired"


# The sign-in routes (wave 4, lane W-S). These tests sign in over HTTP, the way the web grid
# will, then attack the tokens that came back.


def _http_sign_in(stack, role=Role.OWNER):
    client = stack.client(*g.extra_routers_from_package())
    got = client.post(
        "/api/auth/token", json={"email": EMAILS_BY_ROLE[role], "password": stack.passwords[role]}
    )
    assert got.status_code == 200
    return client, got.json()


EMAILS_BY_ROLE = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}


def _me(client, access_token):
    return client.get("/api/me", headers={"Authorization": f"Bearer {access_token}"})


def test_a_tampered_access_token_from_the_sign_in_route_is_refused(stack):
    client, tokens = _http_sign_in(stack, Role.VIEWER)
    assert _me(client, tokens["access_token"]).status_code == 200
    head, body, signature = tokens["access_token"].split(".")
    flipped = signature[:-2] + ("AA" if not signature.endswith("AA") else "BB")
    for tampered in (f"{head}.{body}.{flipped}", f"{head}.{body}x.{signature}", f"{body}.{head}.x"):
        got = _me(client, tampered)
        assert got.status_code == 401, tampered[-12:]
        assert got.json()["code"] == "invalid_token"


def test_an_expired_access_token_from_the_sign_in_route_is_refused(stack, monkeypatch):
    client, tokens = _http_sign_in(stack)
    assert _me(client, tokens["access_token"]).status_code == 200
    monkeypatch.setattr(stack.provider, "_now", lambda: time.time() + 60 * 60 + 1)
    got = _me(client, tokens["access_token"])
    assert got.status_code == 401 and got.json()["code"] == "token_expired"


def test_a_refresh_token_cannot_be_used_after_sign_out(stack):
    client, tokens = _http_sign_in(stack)
    assert (
        client.post("/api/auth/sign-out", json={"refresh_token": tokens["refresh_token"]})
    ).status_code == 204
    got = client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert got.status_code == 401 and got.json()["code"] == "invalid_token"


def test_a_reused_refresh_token_is_refused_and_ends_the_users_sessions(stack, monkeypatch):
    client, first = _http_sign_in(stack)
    rotated = client.post("/api/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200
    # two requests that raced share one pair; a reuse later than that is a stolen copy
    monkeypatch.setattr(stack.provider, "_now", lambda: time.time() + 60)
    reused = client.post("/api/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert reused.status_code == 401 and reused.json()["code"] == "invalid_token"
    newer = client.post(
        "/api/auth/refresh", json={"refresh_token": rotated.json()["refresh_token"]}
    )
    assert newer.status_code == 401


def test_an_unknown_email_and_a_known_one_make_the_same_two_checks(stack, monkeypatch):
    """Asserts the CALL, never the elapsed time, so the test cannot flake on a slow runner.

    Lane W-ACCT: every failed sign-in makes TWO checks, so the time taken says neither whether
    the email exists nor whether it has a pending password (Q136). The unknown email checks only
    the dummy hash; the known one checks its own hash first, then the dummy (nothing pending)."""
    from finhive_app.infrastructure.auth import local_provider

    calls: list[str] = []
    real = local_provider._hasher

    class Spy:
        def verify(self, hash_, password):
            calls.append(hash_)
            return real.verify(hash_, password)

    monkeypatch.setattr(local_provider, "_hasher", Spy())
    client = stack.client(*g.extra_routers_from_package())
    body = {"email": "nobody@finhive.local", "password": stack.passwords[Role.OWNER]}
    assert client.post("/api/auth/token", json=body).status_code == 401
    assert calls == [local_provider._DUMMY_HASH] * 2
    calls.clear()
    body = {"email": EMAILS_BY_ROLE[Role.OWNER], "password": "wrong-password-here"}
    assert client.post("/api/auth/token", json=body).status_code == 401
    assert len(calls) == 2 and calls[0] != local_provider._DUMMY_HASH
    assert calls[1] == local_provider._DUMMY_HASH


def test_the_failed_sign_in_limit_answers_alike_for_a_real_and_a_made_up_account(stack):
    from finhive_app.infrastructure.auth.throttle import MAX_FAILURES

    app = stack.client(*g.extra_routers_from_package()).app
    answers = []
    for host, email in (("10.1.0.1", EMAILS_BY_ROLE[Role.OWNER]), ("10.1.0.2", "nobody@x.test")):
        # one address each, so the per-client lock is not what answers the second
        client = TestClient(app, raise_server_exceptions=False, client=(host, 5000))
        for _ in range(MAX_FAILURES):
            client.post("/api/auth/token", json={"email": email, "password": "wrong-password"})
        answers.append(
            client.post("/api/auth/token", json={"email": email, "password": "wrong-password"})
        )
    real, made_up = answers
    assert real.status_code == made_up.status_code == 429
    assert real.json() == made_up.json()
    assert real.headers["retry-after"].isdigit() and made_up.headers["retry-after"].isdigit()


def test_only_health_and_the_three_sign_in_routes_are_public(stack):
    app = _real_app(stack)
    public = {
        (m, r.path_format)
        for r in g.api_routes(app)
        for m in g.methods_of(r)
        if not g.has_principal(r)
    }
    assert public == g.PUBLIC_ROUTES
    assert public >= g.SIGN_IN_ROUTES  # the guard is not vacuous: the routes are there


def test_a_secret_field_outside_the_sign_in_models_is_still_flagged(stack):
    class Impostor(BaseModel):
        password: str

    def build(router: APIRouter):
        @router.get("/impostor", response_model=Impostor)
        def impostor(p: _principal(Role.VIEWER)) -> Impostor:
            return Impostor(password="x")  # noqa: S106

    found = "\n".join(g.secret_field_violations(stack.client(_probe(build)).app))
    assert "Impostor.password" in found


# =========================================================================== API3


def test_responses_hold_exactly_the_declared_model_fields(stack):
    client = stack.client()
    secrets_seen = _secret_strings(stack)
    for role in Role:
        got = client.get("/api/me", headers=stack.auth(role))
        route = next(r for r in g.api_routes(client.app) if r.path_format == "/api/me")
        assert set(got.json()) == set(route.response_model.model_fields)
        for secret in secrets_seen:
            assert secret not in got.text
    health = client.get("/api/admin/health")
    route = next(r for r in g.api_routes(client.app) if r.path_format == "/api/admin/health")
    assert set(health.json()) == set(route.response_model.model_fields)


def _secret_strings(stack) -> list[str]:
    """Everything a response must never carry: password hashes, token digests and tokens."""
    accounts = json.loads(stack.provider.accounts_file.read_text())
    found = [a["password_hash"] for a in accounts["accounts"]]
    tokens = stack.provider.sign_in("owner@finhive.local", stack.passwords[Role.OWNER])
    import hashlib

    found += [
        tokens.refresh_token,
        hashlib.sha256(tokens.refresh_token.encode()).hexdigest(),
        stack.passwords[Role.OWNER],
        "$argon2",
        "password_hash",
        "token_hash",
    ]
    assert all(found) and len(found) >= 6
    return found


def test_a_response_model_filters_a_field_it_does_not_declare(stack):
    """If a route returns a dict or object holding a hash or an internal id, the
    declared response model is what stops it leaving."""

    class Out(BaseModel):
        name: str

    def build(router: APIRouter):
        @router.get("/leak", response_model=Out)
        def leak(p: _principal(Role.VIEWER)) -> dict:
            return {"name": "x", "password_hash": "$argon2id$leak", "id": 17, "token_hash": "abc"}

    got = stack.client(_probe(build)).get(f"{PROBE}/leak", headers=stack.auth(Role.VIEWER))
    assert got.json() == {"name": "x"}


def test_no_response_or_request_model_has_a_secret_or_internal_field(stack):
    assert g.secret_field_violations(_real_app(stack)) == []

    class Bad(BaseModel):
        password_hash: str
        id: int

    class EvilRequest(BaseModel):
        role: str
        reference_id: str

    def build(router: APIRouter):
        @router.get("/bad", response_model=Bad)
        def bad(p: _principal(Role.VIEWER)) -> Bad:
            return Bad(password_hash="x", id=1)  # noqa: S106

        @router.patch("/evil")
        def evil(body: EvilRequest, p: _principal(Role.VIEWER)) -> dict:
            return {}

    class Sneaky(BaseModel):
        refresh_token: str
        encryption_key: str
        apiKey: str  # noqa: N815
        db_credential: str

    def build_sneaky(router: APIRouter):
        @router.get("/sneaky", response_model=Sneaky)
        def sneaky(p: _principal(Role.VIEWER)) -> Sneaky:
            return Sneaky(refresh_token="r", encryption_key="e", apiKey="a", db_credential="c")  # noqa: S106

    found = "\n".join(g.secret_field_violations(stack.client(_probe(build)).app))
    sneaky = "\n".join(g.secret_field_violations(stack.client(_probe(build_sneaky)).app))
    for name in ("refresh_token", "encryption_key", "apiKey", "db_credential"):
        assert f"Sneaky.{name}" in sneaky, name
    assert "Bad.password_hash" in found and "Bad.id" in found
    assert "EvilRequest.role" in found and "PATCH" in found and "reference_id" in found


def test_every_route_declares_a_response_model(stack):
    assert g.routes_without_response_model(_real_app(stack)) == []

    def build(router: APIRouter):
        @router.get("/untyped")
        def untyped(p: _principal(Role.VIEWER)):
            return {"anything": 1}

    assert g.routes_without_response_model(stack.client(_probe(build)).app)


# =========================================================================== API4


def test_page_size_parameters_are_bounded(stack):
    assert g.unbounded_page_params(_real_app(stack)) == []

    def build(router: APIRouter):
        @router.get("/open")
        def open_page(p: _principal(Role.VIEWER), limit: int = 10) -> dict:
            return {}

        @router.get("/shut")
        def shut_page(
            p: _principal(Role.VIEWER), limit: Annotated[int, Query(le=100)] = 10
        ) -> dict:
            return {}

    found = g.unbounded_page_params(stack.client(_probe(build)).app)
    assert [f for f in found if "/open" in f] and not [f for f in found if "/shut" in f]


def test_page_parameters_are_found_under_any_spelling(stack):
    def build(router: APIRouter):
        @router.get("/camel")
        def camel(p: _principal(Role.VIEWER), pageSize: int = 10) -> dict:  # noqa: N803
            return {}

        @router.get("/results")
        def results(p: _principal(Role.VIEWER), max_results: int = 10) -> dict:
            return {}

        @router.get("/header-ish")
        def maxcamel(p: _principal(Role.VIEWER), maxResults: int = 10) -> dict:  # noqa: N803
            return {}

    found = "\n".join(g.unbounded_page_params(stack.client(_probe(build)).app))
    for name in ("pageSize", "max_results", "maxResults"):
        assert f"'{name}' has no maximum" in found, name


@contextlib.contextmanager
def _one_loop(client):
    """Send every request through one event loop. A TestClient used outside `with` starts a
    new loop for each request, and on Windows each loop opens a loopback TCP connection (no
    native socketpair, see _spy_on_connections). The burst below is 401 requests per body
    route: 19 routes made 7,619 connections in seconds, which together with the rest of the
    suite's (still in TIME_WAIT) used up the runner's ephemeral ports, and the next loop never
    started (#136). Entering the client would also run the app's lifespan, so only its portal
    is shared."""
    with anyio.from_thread.start_blocking_portal(**client.async_backend) as portal:
        client.portal = portal
        try:
            yield client
        finally:
            client.portal = None


def limit_violations(stack, *routers) -> list[str]:
    """Behavioural API4. For every route that takes a body or changes state: an oversized
    body must get 413, and a burst of requests must meet a 429. Nothing to send today."""
    with _one_loop(stack.client(*routers)) as client:
        return _limit_violations(stack, client)


def _limit_violations(stack, client) -> list[str]:
    problems = []
    for route in g.api_routes(client.app):
        for method in g.methods_of(route):
            if method == "GET" and route.body_field is None:
                continue
            path = g.fill_path(route.path_format)
            headers = {**stack.auth(Role.OWNER), "Content-Type": "application/json"}
            big = client.request(
                method, path, headers=headers, content=b"[" + b"0," * 8_000_000 + b"0]"
            )
            if big.status_code != 413:
                problems.append(
                    f"{method} {route.path_format}: an 8 MB body got {big.status_code}, not 413"
                )
            codes = {
                client.request(method, path, headers=headers, content=b"{}").status_code
                for _ in range(400)
            }
            if 429 not in codes:
                problems.append(f"{method} {route.path_format}: 400 quick requests never met a 429")
    return problems


def test_a_route_that_takes_a_body_needs_a_size_limit_and_a_rate_limit(stack):
    """API4. Every route that takes a body, an upload or changes state is listed below. This
    really sends each one an oversized body and a burst, and fails until the app answers 413
    and 429. Declaring two constants is not a limit, so the check does not look for
    constants."""
    # The name and group filters go in a body, never a URL (Q36). Wave 3: W-C adds the
    # calculator, report generation and the record edit; W-P adds PUT /api/me/preferences (a
    # body) and POST /api/admin/statuses/recompute (changes state, no body); W-A adds the
    # owner's three approval actions; W-L adds the security writes; W-I adds the import upload, its
    # commit and its discard; W-F adds the thumbs note, a body, never a URL (AF4: it is NPI).
    # Wave 4: W-S adds the three sign-in routes (email and password, refresh token), which take
    # no bearer token, so the size and rate limits are all that stand in front of them. W-M adds
    # the Modify save, PUT /api/reports/{report_id}/records (a body of rows, with If-Match). DEL
    # adds the owner's report delete, DELETE /api/reports/{report_id} (changes state, no body).
    # Every one was sent the 8 MB body and the burst. Wave 5 (lane DEPOSITS): the four writes of
    # the Deposits list, which run the security writes' use cases under the security writes' limits.
    assert sorted(g.body_routes(_real_app(stack))) == [
        "DELETE /api/deposits/{reference_id}",
        "DELETE /api/imports/{import_id}",
        # Wave 5 (Q215): the owner's PANs: a sheet (5 MiB), one PAN, a reveal (it writes), a removal.
        "DELETE /api/people/pan-imports/{import_id}",
        "DELETE /api/people/{person_id}/pan",
        "DELETE /api/report-setups/{setup_id}",  # saved report setups (Q239)
        "DELETE /api/reports/{report_id}",
        "DELETE /api/securities/{reference_id}",
        "DELETE /api/security/ask-key",  # the owner's key of the AI service (Q247)
        "PATCH /api/deposits/{reference_id}",
        "PATCH /api/reports/{report_id}/records/{record_id}",
        "PATCH /api/securities/{reference_id}",
        # Lane W-ACCT: the owner's key backup and "Rotate now" (no body), my password change
        # (current password + kind, 4 KiB cap), "I saved it", and the owner's reset (a kind).
        # Fix cycle: "I wrote down the 6 words" (no body; review N4).
        "POST /api/account/key/backup",
        "POST /api/account/key/backup/saved",
        "POST /api/account/key/reminders/confirm",
        "POST /api/account/key/reminders/resend",
        "POST /api/account/key/rotate",
        "POST /api/account/password",
        "POST /api/account/password/saved",
        "POST /api/account/team",
        "POST /api/account/team/{user_id}/off",
        "POST /api/account/team/{user_id}/on",
        "POST /api/account/team/{user_id}/password",
        "POST /api/admin/statuses/recompute",
        "POST /api/agent/turns",
        "POST /api/agent/turns/{turn_id}/cancel",
        "POST /api/agent/turns/{turn_id}/confirm",
        "POST /api/agent/turns/{turn_id}/feedback",
        "POST /api/approvals/{report_id}/approve",
        "POST /api/approvals/{report_id}/reject",
        "POST /api/approvals/{report_id}/revert",
        "POST /api/auth/refresh",
        "POST /api/auth/setup",
        "POST /api/auth/sign-out",
        "POST /api/auth/token",
        "POST /api/calculations",
        "POST /api/deposits",
        "POST /api/deposits/extend",
        "POST /api/deposits/{reference_id}/paid-off",
        "POST /api/imports",
        "POST /api/imports/{import_id}/commit",
        # The locks (Q243, Q245): no body. Activity and Lock for everybody signed in, Lock down for
        # the owner.
        "POST /api/key/activity",
        "POST /api/key/lock",
        "POST /api/key/lock-down",
        # Lane KEY (Q214): the owner's move of the key (password, two words, folder) and the
        # check of a typed folder, both 4 KiB. The restore is served only while locked.
        "POST /api/key/move",
        "POST /api/key/place-check",
        "POST /api/people",
        "POST /api/people/pan-imports",
        "POST /api/people/pan-imports/{import_id}/commit",
        "POST /api/people/{person_id}/pan/reveal",
        "POST /api/report-setups",
        "POST /api/reports",
        "POST /api/securities",
        "POST /api/securities/bulk-delete",
        "POST /api/securities/extend",
        "POST /api/securities/search",
        "POST /api/securities/{reference_id}/paid-off",
        # Lane KEYDUE (Q199): the owner's reminder address list (a body of at most 5 addresses).
        # Lane ASKFIX (Q203): confirm (the code) and resend (one address) sit beside it, above.
        "PUT /api/account/key/reminders",
        "PUT /api/me/preferences",
        "PUT /api/people/pan",
        "PUT /api/reports/{report_id}/records",
        "PUT /api/security/ask-key",
    ]
    assert limit_violations(stack, *g.extra_routers_from_package()) == []


def test_the_limit_guard_flags_a_post_route_without_limits(stack, monkeypatch):
    # The platform now limits every body route (middleware.py), so a route "without limits" is
    # modelled by setting both limits out of reach.
    from finhive_app.api import middleware

    monkeypatch.setattr(middleware, "MAX_BODY_BYTES", 10**9)
    monkeypatch.setattr(middleware, "MAX_BODY_REQUESTS", 10**9)

    def build(router: APIRouter):
        @router.post("/upload")
        def upload(p: _principal(Role.BOOKKEEPER)) -> dict:
            return {}

    assert g.body_routes(stack.client(_probe(build)).app) == [
        "POST /api/admin/statuses/recompute",
        f"POST {PROBE}/upload",
    ]
    found = "\n".join(limit_violations(stack, _probe(build)))
    assert "an 8 MB body got" in found and "never met a 429" in found

    # constants that no code reads do not count as a control
    api_app.MAX_BODY_BYTES = 1_000_000
    api_app.RATE_LIMIT_PER_MINUTE = 60
    try:
        assert limit_violations(stack, _probe(build))
    finally:
        del api_app.MAX_BODY_BYTES, api_app.RATE_LIMIT_PER_MINUTE


def test_a_burst_runs_on_one_event_loop_not_one_per_request(stack, monkeypatch):
    """#136: one loop per request meant 401 loopback connections per body route on Windows,
    and with 19 routes the runner ran out of ports. Two body routes here (recompute and the
    probe): one loop for all 802 requests, not 802 loops."""
    made: list[int] = []
    real_socketpair = socket.socketpair

    def counting_socketpair(*args, **kwargs):
        made.append(1)
        return real_socketpair(*args, **kwargs)

    def build(router: APIRouter):
        @router.post("/upload")
        def upload(p: _principal(Role.BOOKKEEPER)) -> dict:
            return {}

    monkeypatch.setattr(socket, "socketpair", counting_socketpair)
    limit_violations(stack, _probe(build))

    assert len(made) <= 2, f"{len(made)} event loops for one burst"


# =========================================================================== API5


def test_an_owner_route_refuses_a_viewer_and_a_bookkeeper_with_403(stack):
    def build(router: APIRouter):
        @router.get("/owner")
        def owner_only(p: _principal(Role.OWNER)) -> dict:
            return {"ok": True}

        @router.get("/bookkeeper")
        def bookkeeper_up(p: _principal(Role.BOOKKEEPER)) -> dict:
            return {"ok": True}

    client = stack.client(_probe(build))
    for role in (Role.VIEWER, Role.BOOKKEEPER):
        got = client.get(f"{PROBE}/owner", headers=stack.auth(role))
        assert got.status_code == 403, role
        assert got.headers["content-type"].startswith("application/problem+json")
        assert got.json()["code"] == "forbidden"
    assert client.get(f"{PROBE}/owner", headers=stack.auth(Role.OWNER)).status_code == 200
    assert client.get(f"{PROBE}/bookkeeper", headers=stack.auth(Role.VIEWER)).status_code == 403
    assert client.get(f"{PROBE}/bookkeeper", headers=stack.auth(Role.BOOKKEEPER)).status_code == 200


def _lower_role_violations(stack, *routers) -> list[str]:
    """Routes that must be owner-only (anything under /api/admin but health, and any
    non-GET route whose path says approve, reject or revert) and that a viewer or a
    bookkeeper can still reach."""
    client = stack.client(*routers)
    problems = []
    for route in g.api_routes(client.app):
        for method in g.methods_of(route):
            if (method, route.path_format) in g.PUBLIC_ROUTES:
                continue
            owner_only = route.path_format.startswith("/api/admin") or (
                method != "GET" and g.APPROVAL_PATH.search(route.path_format)
            )
            if not owner_only:
                continue
            for role in (Role.VIEWER, Role.BOOKKEEPER):
                got = _send(client, method, route.path_format, stack.auth(role))
                if got.status_code != 403:
                    problems.append(
                        f"{method} {route.path_format}: {role.value} got {got.status_code}"
                    )
    return problems


def test_admin_and_approval_routes_refuse_lower_roles(stack):
    assert _lower_role_violations(stack, *g.extra_routers_from_package()) == []

    def build(router: APIRouter):
        @router.post("/securities/{security_id}/approve")
        def approve(
            security_id: str, p: _principal(Role.BOOKKEEPER)
        ) -> dict:  # wrong: must be owner
            return {}

    found = _lower_role_violations(stack, _probe(build))
    assert any("approve" in f and "bookkeeper got 200" in f for f in found)


def test_undo_rollback_and_accept_routes_are_owner_only_too(stack):
    """The app already has an undo-approved-report flow; its route will be named like these."""

    def build(router: APIRouter):
        @router.post("/reports/{rid}/undo")
        def undo(rid: str, p: _principal(Role.BOOKKEEPER)) -> dict:
            return {}

        @router.post("/imports/{iid}/rollback")
        def rollback(iid: str, p: _principal(Role.BOOKKEEPER)) -> dict:
            return {}

        @router.put("/proposals/{pid}/accept")
        def accept(pid: str, p: _principal(Role.BOOKKEEPER)) -> dict:
            return {}

        @router.post("/reports/{rid}/restore")
        def restore(rid: str, p: _principal(Role.BOOKKEEPER)) -> dict:
            return {}

    found = "\n".join(_lower_role_violations(stack, _probe(build)))
    for verb in ("undo", "rollback", "accept", "restore"):
        assert f"/{verb}: bookkeeper got 200" in found, verb


def test_every_route_but_health_depends_on_the_principal(stack):
    assert g.principal_violations(_real_app(stack)) == []

    def build(router: APIRouter):
        @router.get("/open")
        def open_route() -> dict:
            return {}

    assert g.principal_violations(stack.client(_probe(build)).app) == [
        f"GET {PROBE}/open: no principal dependency"
    ]


# =========================================================================== API7


def test_no_route_takes_a_url_or_an_address(stack):
    assert g.url_field_violations(_real_app(stack)) == []

    class Hook(BaseModel):
        callback_url: str

    def build(router: APIRouter):
        @router.post("/fetch")
        def fetch(body: Hook, p: _principal(Role.VIEWER), url: str = "") -> dict:
            return {}

    found = "\n".join(g.url_field_violations(stack.client(_probe(build)).app))
    assert "'url'" in found and "'callback_url'" in found


def test_the_api_package_makes_no_outbound_call():
    files = g.python_files(g.API_DIR)
    assert files
    for path in files:
        assert g.outbound_imports(path.read_text()) == [], f"{path.name} imports an outbound client"
    assert g.outbound_imports(
        "import httpx\nfrom urllib.request import urlopen\nimport socket"
    ) == [
        "httpx",
        "socket",
        "urllib.request",
    ]


def _spy_on_connections(monkeypatch) -> list:
    """Record the address of every socket connect, except the one inside socketpair().

    Windows has no native socketpair(): Python builds one from a 127.0.0.1 listener and
    a connect(). Every asyncio event loop makes a socketpair for its self-pipe, so the
    TestClient's own loop showed up as two loopback connects on the Windows runner
    (292a10a). Only the connect that socketpair() makes for itself is skipped. Any other
    connect, a loopback one included, is still recorded.
    """
    seen: list = []
    inside = threading.local()
    real_connect = socket.socket.connect
    real_socketpair = socket.socketpair

    def socketpair(*args, **kwargs):
        inside.active = True
        try:
            return real_socketpair(*args, **kwargs)
        finally:
            inside.active = False

    def connect(sock, address):
        if not getattr(inside, "active", False):
            seen.append(address)
        return real_connect(sock, address)

    monkeypatch.setattr(socket, "socketpair", socketpair)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", lambda s, a: seen.append(a) or 1)
    return seen


def test_the_connection_spy_skips_only_the_connect_inside_socketpair(monkeypatch):
    fallback = getattr(socket, "_fallback_socketpair", None)  # Python 3.12 and later
    if fallback is None:
        pytest.skip("this Python has no pure-Python socketpair to stand in for Windows")
    monkeypatch.setattr(socket, "socketpair", fallback)  # how Windows builds socketpair
    seen = _spy_on_connections(monkeypatch)
    left, right = socket.socketpair()
    left.close()
    right.close()
    assert seen == []
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        socket.create_connection(("127.0.0.1", port)).close()
    assert seen == [("127.0.0.1", port)]


def test_a_url_in_a_request_triggers_no_connection(stack, monkeypatch):
    seen = _spy_on_connections(monkeypatch)
    client = stack.client()
    attack = {
        "url": "http://169.254.169.254/latest/meta-data",
        "callback": "http://127.0.0.1:1/x",
        "redirect": "file:///etc/passwd",
        "host": "internal.example",
    }
    for path in ("/api/me", "/api/admin/health"):
        got = client.get(
            path,
            params=attack,
            headers={
                **stack.auth(Role.OWNER),
                "Referer": attack["url"],
                "X-Forwarded-Host": "internal.example",
            },
        )
        assert got.status_code == 200
    assert seen == []


# =========================================================================== API8


def test_debug_is_off_and_docs_sit_under_api(stack):
    app = stack.client().app
    assert app.debug is False
    assert app.docs_url == "/api/docs" and app.openapi_url == "/api/openapi.json"
    assert app.redoc_url is None
    assert g.other_route_paths(app) - g.FRAMEWORK_PATHS == set()

    # an error never switches on a debugger page
    def build(router: APIRouter):
        @router.get("/boom")
        def boom() -> dict:
            raise RuntimeError("secret path /Users/x/ledger.db")

    got = stack.client(_probe(build)).get(f"{PROBE}/boom")
    assert got.status_code == 500 and "Traceback" not in got.text and "/Users/" not in got.text


def test_cors_is_off(stack):
    app = stack.client().app
    assert not [m for m in app.user_middleware if "cors" in m.cls.__name__.lower()]
    client = stack.client()
    simple = client.get("/api/admin/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in {k.lower() for k in simple.headers}
    preflight = client.options(
        "/api/me",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert preflight.status_code == 405
    assert "access-control-allow-origin" not in {k.lower() for k in preflight.headers}


def test_the_local_server_binds_to_127_0_0_1_only():
    assert api_app.LOCAL_HOST == "127.0.0.1" and api_app.LOCAL_PORT == 8765
    offenders = []
    suffixes = {".py", ".sh", ".bat", ".md", ".toml", ".yml", ".yaml", ".cfg", ".ini"}
    skip = {".git", "node_modules", ".venv", "__pycache__", "output", "input", "web", "security"}
    for root, dirs, names in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in skip]
        for name in names:
            path = Path(root, name)
            if path.suffix not in suffixes:
                continue
            for number, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
                api_cmd = "uvicorn" in line and "finhive_app.api" in line and "--host" in line
                if api_cmd and "--host 127.0.0.1" not in line:
                    offenders.append(f"{path.name}:{number}: {line.strip()}")
                if re.search(r"--host[ =]0\.0\.0\.0", line) and "finhive_app" in line:
                    offenders.append(f"{path.name}:{number}: {line.strip()}")
    assert offenders == []
    for path in g.python_files(g.PACKAGE_DIR):
        # `hosted_service.py` is the container's entry point (lane DEMO-CLOUD): it binds every
        # interface behind Cloud Run, and refuses to start unless FINHIVE_HOSTED=1 (tested).
        bind_all_allowed = {"app.py", "hosted_service.py"}
        assert '"0.0.0.0"' not in path.read_text() or path.name in bind_all_allowed, path


def test_error_bodies_hold_no_stack_trace_path_or_input(stack):
    def build(router: APIRouter):
        @router.get("/boom")
        def boom() -> dict:
            raise ValueError("borrower Ravi Sharma owes 100000 at /Users/x/data/finhive.db")

    got = stack.client(_probe(build)).get(f"{PROBE}/boom")
    assert got.status_code == 500
    assert got.headers["content-type"].startswith("application/problem+json")
    assert got.json() == {
        "type": "about:blank",
        "title": "Something went wrong",
        "status": 500,
        "code": "internal_error",
        "detail": "ValueError",
    }
    for banned in ("Ravi", "100000", "/Users/", "Traceback", 'File "', "finhive.db"):
        assert banned not in got.text
    for response in (got, stack.client().get("/api/me"), stack.client().get("/api/admin/health")):
        names = {k.lower() for k in response.headers}
        assert not names & {"x-powered-by", "x-debug", "x-error-trace", "x-stack"}


def test_a_hosted_entry_point_needs_a_way_to_turn_the_docs_off():
    """API8 for the hosted phase (API_CONVENTIONS rule 20). `create_app` always serves
    /api/docs and /api/openapi.json, which is acceptable on 127.0.0.1 only. The day a
    hosted entry point (api/index.py) exists, create_app must take a switch for them."""
    if not (REPO_ROOT / "api" / "index.py").exists():
        return
    params = set(inspect.signature(api_app.create_app).parameters)
    assert params & {"docs_enabled", "docs", "environment", "expose_docs", "production"}, (
        "api/index.py exists but create_app has no switch to turn the docs routes off"
    )


def test_the_documented_uvicorn_target_exists():
    assert hasattr(api_app, "app")


def test_every_route_lives_under_api(stack):
    app = stack.client().app
    paths = g.other_route_paths(app) | {r.path_format for r in g.api_routes(app)}
    outside = sorted(p for p in paths if not p.startswith("/api/"))
    assert outside == []


def test_unknown_route_and_wrong_method_are_problem_json(stack):
    client = stack.client()
    cases = (
        (client.get("/api/nope"), 404, "not_found"),
        (client.post("/api/me", headers=stack.auth(Role.VIEWER)), 405, "method_not_allowed"),
    )
    for got, status, code in cases:
        assert got.headers["content-type"].startswith("application/problem+json")
        assert {"code", "status", "title"} <= set(got.json())
        assert (got.status_code, got.json()["code"]) == (status, code)


def test_a_validation_error_never_echoes_the_input(stack):
    def build(router: APIRouter):
        @router.get("/typed")
        def typed(p: _principal(Role.VIEWER), amount: int = 0) -> dict:
            return {}

    got = stack.client(_probe(build)).get(
        f"{PROBE}/typed", params={"amount": "Ravi Sharma 100000"}, headers=stack.auth(Role.VIEWER)
    )
    assert got.status_code == 422
    assert "Ravi Sharma" not in got.text and "100000" not in got.text
    assert got.headers["content-type"].startswith("application/problem+json")
    assert got.json()["code"] == "validation_failed"
    # it names WHERE (the field) and WHY (a stable type), never WHAT was sent
    assert got.json()["errors"] == [{"loc": ["query", "amount"], "code": "int_parsing"}]


def test_json_responses_carry_nosniff_and_authenticated_ones_no_store(stack):
    got = stack.client().get("/api/me", headers=stack.auth(Role.VIEWER))
    assert got.headers.get("x-content-type-options") == "nosniff"
    assert "no-store" in got.headers.get("cache-control", "")


# =========================================================================== API9


def test_every_route_is_in_the_snapshot_and_in_the_openapi_document(stack):
    app = _real_app(stack)
    snapshot = json.loads(SNAPSHOT.read_text())
    document = app.openapi()
    for route in g.api_routes(app):
        assert route.include_in_schema, f"{route.path_format} is hidden from the OpenAPI document"
        assert route.path_format.startswith("/api/")
        for method in g.methods_of(route):
            assert method.lower() in snapshot["paths"].get(route.path_format, {}), (
                f"{method} {route.path_format} is not in tests/api/openapi.json"
            )
            assert method.lower() in document["paths"][route.path_format]
    real = {(m.lower(), r.path_format) for r in g.api_routes(app) for m in g.methods_of(r)}
    listed = {(m, p) for p, item in snapshot["paths"].items() for m in item}
    assert listed == real, "the snapshot lists a route the app does not have, or the reverse"
    unknown = g.other_route_paths(app) - g.FRAMEWORK_PATHS
    assert unknown == set(), f"routes or mounts outside the OpenAPI inventory: {unknown}"


def test_the_route_walker_sees_every_route_the_openapi_document_lists(stack):
    """The guards read routes through `g.api_routes`. FastAPI 0.165 hides included routers
    behind a lazy wrapper, which made a plain `app.routes` scan see no route at all and every
    guard pass vacuously. This ties the walker to the OpenAPI document so a FastAPI change
    that hides routes again fails here, loudly."""
    app = stack.client().app
    walked = {(m.lower(), r.path_format) for r in g.api_routes(app) for m in g.methods_of(r)}
    listed = {(m, p) for p, item in app.openapi()["paths"].items() for m in item}
    assert walked == listed and len(walked) >= 2
    assert not [r for r in app.routes if isinstance(r, g.APIRoute)] or walked


def test_the_inventory_check_sees_a_hidden_route(stack):
    def build(router: APIRouter):
        @router.get("/secret", include_in_schema=False)
        def secret(p: _principal(Role.VIEWER)) -> dict:
            return {}

    app = stack.client(_probe(build)).app
    hidden = [r.path_format for r in g.api_routes(app) if not r.include_in_schema]
    assert hidden == [f"{PROBE}/secret"]
    assert f"{PROBE}/secret" not in app.openapi()["paths"]
    snapshot = json.loads(SNAPSHOT.read_text())
    assert f"{PROBE}/secret" not in snapshot["paths"]


def test_every_router_module_is_a_named_service():
    routers = g.API_DIR / "routers"
    if not routers.is_dir():
        return
    names = {p.stem for p in routers.glob("*.py") if p.stem != "__init__"}
    assert names <= set(api_app.ROUTERS), (
        f"router files outside ROUTERS: {names - set(api_app.ROUTERS)}"
    )


# ========================================================================== API10


def test_every_outbound_client_is_built_with_a_timeout():
    for path in g.python_files(g.PACKAGE_DIR):
        found = g.calls_without_timeout(path.read_text())
        assert found == [], f"{path.relative_to(g.PACKAGE_DIR)}: {found}"
    bad = "import httpx\nc = httpx.Client()\nhttpx.get('http://x')\nOpenAI(base_url='x')\nurlopen('u')"
    assert len(g.calls_without_timeout(bad)) == 4
    assert g.calls_without_timeout("c = httpx.Client(timeout=10.0)\nOpenAI(timeout=5)") == []


def test_the_real_outbound_clients_carry_their_timeouts(monkeypatch):
    # Supabase JWKS and sign-in: the default client.
    supabase = SupabaseIdentityProvider("https://p.supabase.test", "anon")
    timeout = supabase._client.timeout
    assert all(
        v is not None and 0 < v <= 30 for v in (timeout.connect, timeout.read, timeout.write)
    )
    supabase._client.close()

    # OpenRouter: LLMSettings refuses a missing, zero or huge timeout, and the SDK gets it.
    settings = LLMSettings(
        base_url="https://openrouter.ai/api/v1",
        model="openai/gpt-6-luna",
        api_key_env="K",
        max_steps=6,
        timeout_s=45,
    )
    client = OpenAICompatClient(settings, api_key="test-key")
    assert client._client.timeout == 45
    for bad in (0, -1, 301):
        with pytest.raises(ValueError):
            LLMSettings(
                base_url="https://x.test/v1",
                model="m/n",
                api_key_env="K",
                max_steps=6,
                timeout_s=bad,
            )
    with pytest.raises(ValueError):
        LLMSettings(base_url="https://x.test/v1", model="m/n", api_key_env="K", max_steps=6)

    # Arize OTLP exporter: built with a short timeout.
    from finhive_app.infrastructure.tracing import arize
    from opentelemetry.exporter.otlp.proto.http import trace_exporter

    built: dict = {}

    class Recording:
        def __init__(self, **kwargs):
            built.update(kwargs)

        def export(self, spans):  # pragma: no cover - never reached, no spans are made
            raise AssertionError("no export expected")

        def shutdown(self):
            pass

        def force_flush(self, timeout_millis=30000):
            return True

    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", Recording)
    from tests.unit.infrastructure.tracing.demo_turn import ledger_gate

    tracer = arize.ArizeTurnTracer(ledger_gate(), api_key="a" * 32, space_id="U3BhY2U6MTIzNDU=")
    try:
        assert 0 < built["timeout"] <= 5
        assert 0 < arize.EXPORT_TIMEOUT_S <= 5 and 0 < arize.FLUSH_MAX_MS <= 5000
    finally:
        tracer.shutdown()


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"keys": "nope"}),
        httpx.Response(200, json={"keys": [1, "two", None]}),
        httpx.Response(200, json={"keys": [{"kty": "RSA"}]}),
        httpx.Response(200, json=[]),
        httpx.Response(200, content=b"null"),
        httpx.Response(500, json={"error": "x"}),
        httpx.Response(302, headers={"location": "http://169.254.169.254/"}),
        "timeout",
    ],
    ids=[
        "html",
        "empty-object",
        "keys-string",
        "keys-junk",
        "key-incomplete",
        "list",
        "null",
        "http-500",
        "redirect",
        "read-timeout",
    ],
)
def test_a_malformed_jwks_reply_is_a_refusal_and_never_a_crash(reply):
    def handler(request: httpx.Request) -> httpx.Response:
        if reply == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        return reply

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=10.0)
    provider = SupabaseIdentityProvider("https://p.supabase.test", "anon", client=client)
    token = jwt.encode(
        {"sub": "u", "aud": "authenticated"}, "k" * 40, algorithm="HS256", headers={"kid": "k1"}
    )
    with pytest.raises(IdentityError):
        provider.verify(token)
