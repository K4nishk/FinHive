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
from loan_manager.api.deps import CursorCodecDep
from loan_manager.api.errors import InvalidCursorError
from loan_manager.api.models.common import Page
from loan_manager.api.paging import MAX_CURSOR_CHARS, CursorCodec

KEY = b"k" * 32


def _tamper(token: str, part: int, new: bytes | None = None) -> str:
    pieces = token.split(".")
    raw = base64.urlsafe_b64decode(pieces[part] + "=" * (-len(pieces[part]) % 4))
    raw = new if new is not None else bytes([raw[0] ^ 1]) + raw[1:]
    pieces[part] = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return ".".join(pieces)


def test_a_cursor_round_trips_its_position():
    codec = CursorCodec(KEY)
    token = codec.encode("loans", {"ref": "L-0042", "n": 7, "flag": True, "gone": None})
    assert codec.decode("loans", token) == {"ref": "L-0042", "n": 7, "flag": True, "gone": None}


def test_no_cursor_means_page_one():
    assert CursorCodec(KEY).decode("loans", None) is None


def test_a_cursor_is_url_safe_and_short():
    token = CursorCodec(KEY).encode("loans", {"ref": "L-0042"})
    assert len(token) < 120 and all(c.isalnum() or c in "._-" for c in token)


def test_a_cursor_made_with_another_key_is_refused():
    token = CursorCodec(KEY).encode("loans", {"ref": "L-1"})
    with pytest.raises(InvalidCursorError):
        CursorCodec(b"x" * 32).decode("loans", token)


def test_a_cursor_for_one_list_is_refused_on_another():
    codec = CursorCodec(KEY)
    token = codec.encode("loans", {"ref": "L-1"})
    with pytest.raises(InvalidCursorError):
        codec.decode("reports", token)


def test_an_edited_position_is_refused():
    codec = CursorCodec(KEY)
    token = codec.encode("loans", {"ref": "L-1"})
    forged = _tamper(
        token, 1, json.dumps({"ref": "L-2"}, separators=(",", ":"), sort_keys=True).encode()
    )
    with pytest.raises(InvalidCursorError):
        codec.decode("loans", forged)


def test_an_edited_signature_is_refused():
    codec = CursorCodec(KEY)
    with pytest.raises(InvalidCursorError):
        codec.decode("loans", _tamper(codec.encode("loans", {"ref": "L-1"}), 2))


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
        CursorCodec(KEY).decode("loans", token)


def test_a_signed_position_that_is_not_an_object_is_refused():
    codec = CursorCodec(KEY)
    payload = b"[1,2]"
    mac = base64.urlsafe_b64encode(codec._mac("loans", payload)).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
    with pytest.raises(InvalidCursorError):
        codec.decode("loans", f"c1.{body}.{mac}")


def test_a_position_must_hold_scalars_and_stay_small():
    codec = CursorCodec(KEY)
    with pytest.raises(TypeError):
        codec.encode("loans", {"ref": ["a"]})  # type: ignore[dict-item]
    with pytest.raises(TypeError):
        codec.encode("loans", {"price": 1.5})  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        codec.encode("loans", {"ref": "x" * 600})


def test_each_codec_gets_its_own_key_by_default():
    token = CursorCodec().encode("loans", {"ref": "L-1"})
    with pytest.raises(InvalidCursorError):
        CursorCodec().decode("loans", token)


# ---- over HTTP: a router uses the codec and Page[T] --------------------------------------------

ROWS = [f"L-{n:04d}" for n in range(1, 8)]


def _router() -> APIRouter:
    router = APIRouter(prefix="/api/_rows")

    @router.get("", response_model=Page[str])
    def rows(
        codec: CursorCodecDep,
        cursor: str | None = None,
        limit: Annotated[int, Query(ge=1, le=5)] = 3,
    ):
        after = codec.decode("rows", cursor)
        start = ROWS.index(after["ref"]) + 1 if after else 0
        window = ROWS[start : start + limit + 1]
        more = len(window) > limit
        window = window[:limit]
        return Page(
            items=window, next_cursor=codec.encode("rows", {"ref": window[-1]}) if more else None
        )

    return router


@pytest.fixture
def client() -> TestClient:
    app = create_app(SimpleNamespace(), extra_routers=(_router(),), cursor_key=KEY)
    return TestClient(app, raise_server_exceptions=False)


def test_a_client_walks_every_page_with_the_cursor_it_was_given(client):
    seen, cursor = [], None
    for _ in range(5):
        response = client.get("/api/_rows", params={"cursor": cursor} if cursor else {})
        assert response.status_code == 200
        body = response.json()
        seen += body["items"]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == ROWS and cursor is None


def test_a_tampered_cursor_over_http_is_a_400_invalid_cursor_problem(client):
    first = client.get("/api/_rows").json()["next_cursor"]
    response = client.get("/api/_rows", params={"cursor": _tamper(first, 2)})
    assert response.status_code == 400
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "invalid_cursor"
    assert first not in response.text


def test_a_made_up_cursor_over_http_is_a_400_invalid_cursor_problem(client):
    response = client.get("/api/_rows", params={"cursor": "L-0003"})
    assert response.status_code == 400 and response.json()["code"] == "invalid_cursor"
    assert "L-0003" not in response.text
