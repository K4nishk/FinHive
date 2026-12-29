"""Wave 2, lane P (KCH-102): errors and headers.

Every error is problem+json with a stable code, never an echo of the request (scope items
3, 4 and 5). The route under test is a probe under /api/_probe; the real app has two routes.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.testclient import TestClient
from finhive_app.api.app import create_app
from finhive_app.application.interfaces.identity import (
    InvalidTokenError,
    Membership,
    Role,
    VerifiedIdentity,
)
from pydantic import BaseModel, ConfigDict, Field

SECRET = "Ravi Sharma 100000"  # noqa: S105 - a fake borrower name and amount


class _Inner(BaseModel):
    weight: int = 0


class _Provider:
    def verify(self, token: str) -> VerifiedIdentity:
        if token != "viewer":  # noqa: S105 - a fake token in a test
            raise InvalidTokenError("bad")
        return VerifiedIdentity(user_id="u1", email="u1@example.test", provider="local")


class _Members:
    def for_user(self, user_id: str) -> Membership:
        return Membership(user_id=user_id, org_id="org1", org_name="Org", role=Role.VIEWER)


class _Tagged(BaseModel):
    tags: dict[str, int]
    inner: _Inner | None = None


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=5)
    amount: int


def _probe_router() -> APIRouter:
    router = APIRouter(prefix="/api/_probe")

    @router.get("/typed")
    def typed(amount: int = 0, page: int = Query(1, ge=1)) -> dict:
        return {}

    @router.post("/body")
    def body(payload: _Body) -> dict:
        return {}

    @router.post("/tagged")
    def tagged(payload: _Tagged) -> dict:
        return {}

    @router.get("/header")
    def header(x_trace: int = Header(0)) -> dict:
        return {}

    @router.get("/refused")
    def refused() -> dict:
        raise HTTPException(status_code=404, detail=f"security for {SECRET} not found")

    @router.get("/boom/{ref}")
    def boom(ref: str) -> dict:
        raise ValueError(f"borrower {SECRET} owes 100000 at /Users/x/finhive.db")

    return router


@pytest.fixture
def client() -> TestClient:
    container = SimpleNamespace(
        identity_provider=lambda: _Provider(), memberships=lambda: _Members()
    )
    app = create_app(container, extra_routers=(_probe_router(),))
    return TestClient(app, raise_server_exceptions=False)


def _is_problem(response, status: int, code: str) -> dict:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert (body["status"], body["code"]) == (status, code)
    assert set(body) <= {"type", "title", "status", "code", "detail", "errors"}
    return body


# ---- 404 and 405 ---------------------------------------------------------------------


def test_an_unknown_route_is_a_404_problem_that_does_not_echo_the_path(client):
    response = client.get("/api/securities/ravi-sharma-100000")
    body = _is_problem(response, 404, "not_found")
    assert "ravi" not in response.text.lower() and "100000" not in response.text
    assert body["title"] == "Not found"


def test_a_wrong_method_is_a_405_problem_that_keeps_the_allow_header(client):
    response = client.post("/api/me")
    _is_problem(response, 405, "method_not_allowed")
    assert response.headers["allow"] == "GET"


def test_an_http_exception_from_a_route_never_shows_its_own_detail(client):
    response = client.get("/api/_probe/refused")
    _is_problem(response, 404, "not_found")
    assert "Ravi" not in response.text and "100000" not in response.text


# ---- 422 ---------------------------------------------------------------------------------


def test_a_422_names_the_field_and_a_stable_code_and_never_echoes_the_input(client):
    response = client.get("/api/_probe/typed", params={"amount": SECRET, "page": "0"})
    body = _is_problem(response, 422, "validation_failed")
    assert body["errors"] == [
        {"loc": ["query", "amount"], "code": "int_parsing"},
        {"loc": ["query", "page"], "code": "greater_than_equal"},
    ]
    assert "Ravi" not in response.text and "100000" not in response.text


def test_a_422_on_a_body_names_the_body_field_and_not_the_value(client):
    response = client.post("/api/_probe/body", json={"name": SECRET, "amount": "lots"})
    body = _is_problem(response, 422, "validation_failed")
    assert body["errors"] == [
        {"loc": ["body", "name"], "code": "string_too_long"},
        {"loc": ["body", "amount"], "code": "int_parsing"},
    ]
    assert "Ravi" not in response.text and "lots" not in response.text


def test_a_422_hides_the_name_of_a_field_the_client_invented(client):
    response = client.post("/api/_probe/body", json={"name": "a", "amount": 1, "ravi_sharma": 1})
    body = _is_problem(response, 422, "validation_failed")
    assert body["errors"] == [{"loc": ["body", "*"], "code": "extra_forbidden"}]
    assert "ravi" not in response.text.lower()


def test_a_422_never_echoes_the_key_of_a_free_form_dict_field(client):
    response = client.post("/api/_probe/tagged", json={"tags": {"Ravi_Sharma": "lots"}})
    body = _is_problem(response, 422, "validation_failed")
    assert body["errors"] == [{"loc": ["body", "tags", "*"], "code": "int_parsing"}]
    assert "Ravi" not in response.text and "lots" not in response.text


def test_a_422_still_names_a_declared_nested_field(client):
    response = client.post("/api/_probe/tagged", json={"tags": {}, "inner": {"weight": "x"}})
    body = _is_problem(response, 422, "validation_failed")
    assert body["errors"] == [{"loc": ["body", "inner", "weight"], "code": "int_parsing"}]


def test_a_422_on_a_header_names_the_header_and_not_its_value(client):
    response = client.get("/api/_probe/header", headers={"x-trace": SECRET})
    body = _is_problem(response, 422, "validation_failed")
    assert body["errors"] == [{"loc": ["header", "x-trace"], "code": "int_parsing"}]
    assert "Ravi" not in response.text


def test_a_422_for_a_body_that_is_not_json_names_no_part_of_it(client):
    response = client.post(
        "/api/_probe/body",
        content=f'{{"name": "{SECRET}"',
        headers={"content-type": "application/json"},
    )
    body = _is_problem(response, 422, "validation_failed")
    assert body["errors"][0]["code"] == "json_invalid"
    assert "Ravi" not in response.text


def test_a_422_lists_at_most_twenty_fields():
    rows = APIRouter(prefix="/api/_rows")

    @rows.post("")
    def post_rows(payload: list[int]) -> dict:  # pragma: no cover - never reached
        return {}

    container = SimpleNamespace(
        identity_provider=lambda: _Provider(), memberships=lambda: _Members()
    )
    http = TestClient(create_app(container, extra_routers=(rows,)), raise_server_exceptions=False)
    response = http.post("/api/_rows", json=["x"] * 30)
    assert response.status_code == 422 and len(response.json()["errors"]) == 20


# ---- 500 ---------------------------------------------------------------------------------


def test_an_unhandled_error_is_a_500_problem_with_the_type_name_and_no_message(client):
    response = client.get("/api/_probe/boom/ravi-100000")
    body = _is_problem(response, 500, "internal_error")
    assert body["detail"] == "ValueError" and body["title"] == "Something went wrong"
    for banned in ("Ravi", "100000", "/Users/", "Traceback", "finhive.db"):
        assert banned not in response.text


def test_an_unhandled_error_logs_the_type_and_the_route_never_the_message(client, caplog):
    with caplog.at_level(logging.INFO):
        client.get("/api/_probe/boom/ravi-100000")
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("finhive_app"))
    assert "ValueError" in text and "GET /api/_probe/boom/{ref}" in text
    for banned in ("Ravi", "100000", "/Users/", "finhive.db", "ravi-100000"):
        assert banned not in text


# ---- headers ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/api/admin/health", 200),
        ("GET", "/api/me", 401),
        ("GET", "/api/nope", 404),
        ("POST", "/api/me", 405),
        ("GET", "/api/_probe/typed?amount=x", 422),
        ("GET", "/api/_probe/boom/x", 500),
        ("GET", "/api/openapi.json", 200),
        ("GET", "/api/docs", 200),
    ],
)
def test_every_response_carries_nosniff_and_no_store(client, method, path, status):
    response = client.request(method, path)
    assert response.status_code == status
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("cache-control") == "no-store"


def test_a_signed_in_response_carries_the_headers_too(client):
    response = client.get("/api/me", headers={"Authorization": "Bearer viewer"})
    assert response.status_code == 200
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("cache-control") == "no-store"


def test_a_route_cannot_loosen_the_cache_header(client):
    router = APIRouter(prefix="/api/_cache")

    @router.get("")
    def cached() -> dict:
        from fastapi import Response

        return Response(
            '{"a":1}', media_type="application/json", headers={"Cache-Control": "max-age=999"}
        )

    container = SimpleNamespace(
        identity_provider=lambda: _Provider(), memberships=lambda: _Members()
    )
    http = TestClient(create_app(container, extra_routers=(router,)), raise_server_exceptions=False)
    assert http.get("/api/_cache").headers.get("cache-control") == "no-store"


# ---- docs stay under /api ----------------------------------------------------------------------


def test_the_swagger_oauth_redirect_is_not_served(client):
    response = client.get("/docs/oauth2-redirect")
    _is_problem(response, 404, "not_found")
    paths = {getattr(route, "path", None) for route in client.app.routes}
    assert "/docs/oauth2-redirect" not in paths and "/api/docs/oauth2-redirect" not in paths


def test_the_422_is_documented_as_a_problem_in_the_openapi_document(client):
    document = client.get("/api/openapi.json").json()
    schema = document["paths"]["/api/_probe/typed"]["get"]["responses"]["422"]
    assert schema["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Problem"
    }
    assert "HTTPValidationError" not in document["components"]["schemas"]


def test_an_error_after_the_response_started_does_not_escape_the_app(caplog):
    """The server prints whatever escapes the app, message included, so nothing may."""
    import asyncio

    from fastapi.responses import StreamingResponse

    router = APIRouter(prefix="/api/_probe")

    @router.get("/stream")
    def stream() -> StreamingResponse:
        def chunks():
            yield b"first chunk"
            raise RuntimeError(f"stream broke for {SECRET}")

        return StreamingResponse(chunks())

    app = create_app(SimpleNamespace(), extra_routers=(router,))
    sent: list[dict] = []

    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()  # the client stays connected

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/_probe/stream",
        "raw_path": b"/api/_probe/stream",
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
        "scheme": "http",
        "client": ("testclient", 1),
        "root_path": "",
        "http_version": "1.1",
    }
    with caplog.at_level(logging.INFO):
        try:
            asyncio.run(app(scope, receive, send))
        except Exception as exc:  # noqa: BLE001
            pytest.fail(f"{type(exc).__name__} escaped the app after the response had started")
    assert sent[0]["status"] == 200
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("finhive_app"))
    assert "RuntimeError" in text and "Ravi" not in text and "100000" not in text
