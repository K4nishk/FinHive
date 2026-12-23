"""Wave 2, lane P (KCH-120): the opaque cursor for keyset paging (scope item 6)."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Annotated

import pytest
from fastapi import APIRouter, Query
from fastapi.testclient import TestClient
from loan_manager.api.app import create_app
from loan_manager.api.deps import CursorsDep
from loan_manager.api.errors import InvalidCursorError
from loan_manager.api.models.common import Page
from loan_manager.api.paging import MAX_CURSOR_CHARS, CursorCodec, RequestCursors
from loan_manager.application.interfaces.identity import (
    InvalidTokenError,
    Membership,
    Principal,
    Role,
    VerifiedIdentity,
)

KEY = b"k" * 32


def _tamper(token: str, part: int, new: bytes | None = None) -> str:
    pieces = token.split(".")
    raw = base64.urlsafe_b64decode(pieces[part] + "=" * (-len(pieces[part]) % 4))
    raw = new if new is not None else bytes([raw[0] ^ 1]) + raw[1:]
    pieces[part] = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return ".".join(pieces)


def test_a_cursor_round_trips_its_position():
    codec = CursorCodec(KEY)
    token = codec.encode("securities", {"ref": "L-0042", "n": 7, "flag": True, "gone": None})
    assert codec.decode("securities", token) == {
        "ref": "L-0042",
        "n": 7,
        "flag": True,
        "gone": None,
    }


def test_no_cursor_means_page_one():
    assert CursorCodec(KEY).decode("securities", None) is None


def test_a_cursor_is_url_safe_and_short():
    token = CursorCodec(KEY).encode("securities", {"ref": "L-0042"})
    assert len(token) < 120 and all(c.isalnum() or c in "._-" for c in token)


def test_a_cursor_made_with_another_key_is_refused():
    token = CursorCodec(KEY).encode("securities", {"ref": "L-1"})
    with pytest.raises(InvalidCursorError):
        CursorCodec(b"x" * 32).decode("securities", token)


def test_a_cursor_for_one_list_is_refused_on_another():
    codec = CursorCodec(KEY)
    token = codec.encode("securities", {"ref": "L-1"})
    with pytest.raises(InvalidCursorError):
        codec.decode("reports", token)


def test_an_edited_position_is_refused():
    codec = CursorCodec(KEY)
    token = codec.encode("securities", {"ref": "L-1"})
    forged = _tamper(
        token, 1, json.dumps({"ref": "L-2"}, separators=(",", ":"), sort_keys=True).encode()
    )
    with pytest.raises(InvalidCursorError):
        codec.decode("securities", forged)


def test_an_edited_signature_is_refused():
    codec = CursorCodec(KEY)
    with pytest.raises(InvalidCursorError):
        codec.decode("securities", _tamper(codec.encode("securities", {"ref": "L-1"}), 2))


@pytest.mark.parametrize(
    "token",
    [
        "",
        "x",
        "c1",
        "c1..",
        "c1.a.b",
        "c2.e30.AAAA",
        "c1.e30.AAAA.extra",
        "c1.%%%.%%%",
        "c1.é.é",
        "a" * (MAX_CURSOR_CHARS + 1),
    ],
)
def test_a_malformed_cursor_is_refused(token):
    with pytest.raises(InvalidCursorError):
        CursorCodec(KEY).decode("securities", token)


def test_a_signed_position_that_is_not_an_object_is_refused():
    codec = CursorCodec(KEY)
    payload = b"[1,2]"
    mac = base64.urlsafe_b64encode(codec._mac("securities", payload)).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
    with pytest.raises(InvalidCursorError):
        codec.decode("securities", f"c1.{body}.{mac}")


def test_a_position_must_hold_scalars_and_stay_small():
    codec = CursorCodec(KEY)
    with pytest.raises(TypeError):
        codec.encode("securities", {"ref": ["a"]})  # type: ignore[dict-item]
    with pytest.raises(TypeError):
        codec.encode("securities", {"price": 1.5})  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        codec.encode("securities", {"ref": "x" * 600})


@pytest.mark.parametrize("key", [b"", b"short", b"k" * 31])
def test_a_cursor_key_shorter_than_32_bytes_is_refused(key):
    with pytest.raises(ValueError):
        CursorCodec(key)


def test_the_app_refuses_to_start_with_an_empty_cursor_key():
    with pytest.raises(ValueError):
        create_app(SimpleNamespace(), cursor_key=b"")


def test_a_cursor_respelled_in_another_base64_form_is_refused():
    codec = CursorCodec(KEY)
    token = codec.encode("securities", {"ref": "L-0042", "x": ">>>???"})  # bytes that use - and _
    version, payload, signature = token.split(".")
    assert "-" in payload + signature or "_" in payload + signature
    plus_slash = ".".join(
        [
            version,
            payload.replace("-", "+").replace("_", "/"),
            signature.replace("-", "+").replace("_", "/"),
        ]
    )
    padded = ".".join([version, payload + "=" * (-len(payload) % 4), signature])
    for respelled in (plus_slash, padded):
        assert respelled != token
        with pytest.raises(InvalidCursorError):
            codec.decode("securities", respelled)
    assert codec.decode("securities", token)["ref"] == "L-0042"


def test_each_codec_gets_its_own_key_by_default():
    token = CursorCodec().encode("securities", {"ref": "L-1"})
    with pytest.raises(InvalidCursorError):
        CursorCodec().decode("securities", token)


# ---- each part of the binding, one at a time ---------------------------------------------------


def _cursors(org="org-a", user="u-1", route="/api/securities") -> RequestCursors:
    principal = Principal(
        user_id=user, email="x@example.test", org_id=org, org_name=org, role=Role.OWNER
    )
    return RequestCursors(CursorCodec(KEY), principal, route)


@pytest.mark.parametrize(
    ("other", "part"),
    [
        (dict(org="org-b"), "organisation"),
        (dict(user="u-2"), "user"),
        (dict(route="/api/reports"), "route"),
    ],
)
def test_a_cursor_is_refused_when_one_part_of_its_binding_differs(other, part):
    token = _cursors().encode({"ref": "L-1"}, status="active")
    stranger = _cursors(**other)
    with pytest.raises(InvalidCursorError):
        stranger.decode(token, status="active")
    assert _cursors().decode(token, status="active") == {"ref": "L-1"}, part


def test_a_cursor_is_refused_when_a_filter_value_or_name_differs():
    token = _cursors().encode({"ref": "L-1"}, status="active", sort="ref")
    for filters in (
        dict(status="closed", sort="ref"),
        dict(status="active"),
        dict(status="active", sort="ref", x=1),
    ):
        with pytest.raises(InvalidCursorError):
            _cursors().decode(token, **filters)
    assert _cursors().decode(token, sort="ref", status="active") == {"ref": "L-1"}  # order is free


def test_a_filter_must_be_plain_json():
    with pytest.raises(TypeError):
        _cursors().encode({"ref": "L-1"}, when=object())


# ---- over HTTP: a router uses CursorsDep and Page[T] ------------------------------------------

ROWS = [f"L-{n:04d}" for n in range(1, 8)]
USERS = {  # token -> (user, org, role)
    "owner-a": ("u-owner", "org-a", Role.OWNER),
    "viewer-a": ("u-viewer", "org-a", Role.VIEWER),
    "owner-b": ("u-other", "org-b", Role.OWNER),
}


class _Provider:
    def verify(self, token: str) -> VerifiedIdentity:
        if token not in USERS:
            raise InvalidTokenError("bad")
        return VerifiedIdentity(
            user_id=USERS[token][0], email=f"{token}@example.test", provider="local"
        )


class _Members:
    def for_user(self, user_id: str) -> Membership:
        (org, role) = next((o, r) for u, o, r in USERS.values() if u == user_id)
        return Membership(user_id=user_id, org_id=org, org_name=org, role=role)


def _lister(router: APIRouter, path: str) -> None:
    @router.get(path, response_model=Page[str])
    def rows(
        cursors: CursorsDep,
        cursor: str | None = None,
        status: str = "active",
        limit: Annotated[int, Query(ge=1, le=5)] = 3,
    ):
        after = cursors.decode(cursor, status=status)
        start = ROWS.index(after["ref"]) + 1 if after else 0
        window = ROWS[start : start + limit + 1]
        more = len(window) > limit
        window = window[:limit]
        next_cursor = cursors.encode({"ref": window[-1]}, status=status) if more else None
        return Page(items=window, next_cursor=next_cursor)


def _router() -> APIRouter:
    router = APIRouter(prefix="/api/_rows")
    _lister(router, "")
    _lister(router, "/twin")  # the same code and parameters on another endpoint
    return router


def _as(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client() -> TestClient:
    container = SimpleNamespace(
        identity_provider=lambda: _Provider(), memberships=lambda: _Members()
    )
    app = create_app(container, extra_routers=(_router(),), cursor_key=KEY)
    return TestClient(app, raise_server_exceptions=False)


def _first_cursor(client, path="/api/_rows", who="owner-a", **params) -> str:
    return client.get(path, params=params, headers=_as(who)).json()["next_cursor"]


def _refused(response) -> None:
    assert response.status_code == 400
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "invalid_cursor"


def test_a_client_walks_every_page_with_the_cursor_it_was_given(client):
    seen, cursor = [], None
    for _ in range(5):
        response = client.get(
            "/api/_rows", params={"cursor": cursor} if cursor else {}, headers=_as("owner-a")
        )
        assert response.status_code == 200
        body = response.json()
        seen += body["items"]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == ROWS and cursor is None


def test_a_cursor_works_again_for_the_same_user_route_and_filter(client):
    cursor = _first_cursor(client, status="closed")
    again = client.get(
        "/api/_rows", params={"cursor": cursor, "status": "closed"}, headers=_as("owner-a")
    )
    assert again.status_code == 200 and again.json()["items"] == ROWS[3:6]


def test_a_cursor_replayed_by_another_user_is_refused(client):
    cursor = _first_cursor(client, who="owner-a")
    _refused(client.get("/api/_rows", params={"cursor": cursor}, headers=_as("viewer-a")))


def test_a_cursor_replayed_in_another_organisation_is_refused(client):
    cursor = _first_cursor(client, who="owner-a")
    _refused(client.get("/api/_rows", params={"cursor": cursor}, headers=_as("owner-b")))


def test_a_cursor_replayed_on_another_endpoint_is_refused(client):
    cursor = _first_cursor(client, path="/api/_rows")
    _refused(client.get("/api/_rows/twin", params={"cursor": cursor}, headers=_as("owner-a")))


def test_a_cursor_replayed_with_another_filter_is_refused(client):
    cursor = _first_cursor(client, status="active")
    _refused(
        client.get(
            "/api/_rows", params={"cursor": cursor, "status": "closed"}, headers=_as("owner-a")
        )
    )


def test_a_cursor_without_its_filter_is_refused_too(client):
    cursor = _first_cursor(client, status="closed")
    _refused(client.get("/api/_rows", params={"cursor": cursor}, headers=_as("owner-a")))


def test_a_tampered_cursor_over_http_is_a_400_invalid_cursor_problem(client):
    first = _first_cursor(client)
    response = client.get(
        "/api/_rows", params={"cursor": _tamper(first, 2)}, headers=_as("owner-a")
    )
    _refused(response)
    assert first not in response.text


def test_a_made_up_cursor_over_http_is_a_400_invalid_cursor_problem(client):
    response = client.get("/api/_rows", params={"cursor": "L-0003"}, headers=_as("owner-a"))
    _refused(response)
    assert "L-0003" not in response.text


def test_the_paging_dependency_needs_a_signed_in_caller(client):
    response = client.get("/api/_rows")
    assert response.status_code == 401 and response.json()["code"] == "invalid_token"
