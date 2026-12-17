"""Lane H-FIX1, slice 1 (H1 threat model T3): the client address behind the proxy.

In hosted mode the Cloudflare Pages Function sets `X-FinHive-Client-IP` and `X-FinHive-Proxy-Key`.
The API counts the address in the first header only when the second equals `FINHIVE_PROXY_KEY`.
Anything else counts by the peer address, as on the desktop. `X-Forwarded-For` is never read.
The probe routes sit under /api/_probe; the limit is lowered to 3 so a test can reach it.
"""

from __future__ import annotations

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import middleware
from loan_manager.api.app import create_app

KEY = "pages-function-shared-secret"  # noqa: S105 - a fake key in a test
LIMIT = 3


def _probe_router() -> APIRouter:
    router = APIRouter(prefix="/api/_probe")

    @router.post("/write")
    def write() -> dict:
        return {}

    @router.get("/who")
    def who(request: Request) -> dict:
        return {"client": request.client.host if request.client else ""}

    return router


def _client(monkeypatch, *, hosted: bool = True, key: str | None = KEY) -> TestClient:
    monkeypatch.setattr(middleware, "MAX_BODY_REQUESTS", LIMIT)
    for name in (config.HOSTED_ENV, config.PROXY_KEY_ENV):
        monkeypatch.delenv(name, raising=False)
    if hosted:
        monkeypatch.setenv(config.HOSTED_ENV, "1")
        # the hosted Host guard (review B1) answers only listed hosts; TestClient's is this one
        monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
    if key is not None:
        monkeypatch.setenv(config.PROXY_KEY_ENV, key)
    return TestClient(create_app(extra_routers=(_probe_router(),)))


def _via(ip: str, key: str = KEY) -> dict[str, str]:
    return {"X-FinHive-Client-IP": ip, "X-FinHive-Proxy-Key": key}


def _fill(client: TestClient, headers: dict[str, str]) -> list[int]:
    return [client.post("/api/_probe/write", headers=headers).status_code for _ in range(LIMIT + 1)]


def test_two_clients_behind_the_proxy_get_separate_buckets(monkeypatch):
    client = _client(monkeypatch)
    assert _fill(client, _via("203.0.113.7")) == [200, 200, 200, 429]
    # A second user behind the same proxy is not counted with the first.
    assert client.post("/api/_probe/write", headers=_via("203.0.113.8")).status_code == 200
    # The first stays limited.
    assert client.post("/api/_probe/write", headers=_via("203.0.113.7")).status_code == 429


def test_a_forged_address_without_the_key_is_ignored(monkeypatch):
    client = _client(monkeypatch)
    codes = [
        client.post(
            "/api/_probe/write", headers={"X-FinHive-Client-IP": f"198.51.100.{n}"}
        ).status_code
        for n in range(LIMIT + 1)
    ]
    assert codes == [200, 200, 200, 429]  # one peer bucket, whatever the header says


def test_a_wrong_key_is_ignored(monkeypatch):
    client = _client(monkeypatch)
    codes = [
        client.post("/api/_probe/write", headers=_via(f"198.51.100.{n}", "wrong")).status_code
        for n in range(LIMIT + 1)
    ]
    assert codes == [200, 200, 200, 429]


def test_x_forwarded_for_is_never_trusted_even_with_the_key_in_place(monkeypatch):
    client = _client(monkeypatch)
    codes = [
        client.post(
            "/api/_probe/write", headers={"X-Forwarded-For": f"198.51.100.{n}"}
        ).status_code
        for n in range(LIMIT + 1)
    ]
    assert codes == [200, 200, 200, 429]
    # And when the key is right, X-Forwarded-For does not override the Function's header.
    seen = client.get(
        "/api/_probe/who", headers={**_via("203.0.113.9"), "X-Forwarded-For": "198.51.100.1"}
    )
    assert seen.json() == {"client": "203.0.113.9"}


def test_the_sign_in_throttle_and_account_routes_see_the_real_client(monkeypatch):
    """They read `request.client.host`: behind the proxy that is the Function's address."""
    client = _client(monkeypatch)
    assert client.get("/api/_probe/who", headers=_via("203.0.113.9")).json() == {
        "client": "203.0.113.9"
    }
    assert client.get("/api/_probe/who", headers=_via("203.0.113.9", "wrong")).json() == {
        "client": "testclient"
    }


def test_an_address_that_is_not_an_ip_is_ignored(monkeypatch):
    client = _client(monkeypatch)
    for bad in ("not-an-ip", "203.0.113.7, 198.51.100.1", "", "999.1.1.1"):
        seen = client.get("/api/_probe/who", headers=_via(bad))
        assert seen.json() == {"client": "testclient"}, bad


def test_an_ipv6_address_is_taken_in_its_canonical_form(monkeypatch):
    client = _client(monkeypatch)
    seen = client.get("/api/_probe/who", headers=_via("2001:DB8:0:0:0:0:0:1"))
    assert seen.json() == {"client": "2001:db8::1"}


def test_a_repeated_header_is_ignored(monkeypatch):
    client = _client(monkeypatch)
    twice = [("X-FinHive-Proxy-Key", KEY), ("X-FinHive-Client-IP", "203.0.113.9")] * 2
    assert client.get("/api/_probe/who", headers=twice).json() == {"client": "testclient"}


def test_outside_hosted_mode_the_headers_change_nothing(monkeypatch):
    """The desktop path: the key is set in the environment by mistake, hosted mode is off."""
    client = _client(monkeypatch, hosted=False)
    assert client.get("/api/_probe/who", headers=_via("203.0.113.9")).json() == {
        "client": "testclient"
    }
    assert _fill(client, _via("203.0.113.7")) == [200, 200, 200, 429]
    assert client.post("/api/_probe/write", headers=_via("203.0.113.8")).status_code == 429


def test_hosted_mode_with_no_key_set_trusts_no_header(monkeypatch):
    client = _client(monkeypatch, key=None)
    assert client.get("/api/_probe/who", headers=_via("203.0.113.9")).json() == {
        "client": "testclient"
    }
    assert client.get("/api/_probe/who", headers=_via("203.0.113.9", "")).json() == {
        "client": "testclient"
    }


def test_the_key_is_compared_in_constant_time(monkeypatch):
    calls: list[tuple[bytes, bytes]] = []
    real = middleware.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(middleware.hmac, "compare_digest", spy)
    client = _client(monkeypatch)
    client.get("/api/_probe/who", headers=_via("203.0.113.9"))
    assert calls == [(KEY.encode(), KEY.encode())]


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, None),
        ({"FINHIVE_PROXY_KEY": "k"}, None),  # hosted mode off
        ({"FINHIVE_HOSTED": "1"}, None),  # no key
        ({"FINHIVE_HOSTED": "1", "FINHIVE_PROXY_KEY": "  "}, None),
        ({"FINHIVE_HOSTED": "1", "FINHIVE_PROXY_KEY": " k "}, "k"),
    ],
)
def test_the_proxy_key_exists_only_in_hosted_mode_with_a_value(env, expected):
    assert config.proxy_key(env) == expected


# ---- IPv6 buckets and bounded memory (lane HFIX-FU, item 3; hfix1 S2) ------------------------


def test_in_hosted_mode_one_ipv6_prefix_is_one_bucket(monkeypatch):
    """A host owns its whole /64: rotating the low 64 bits must not buy fresh buckets."""
    client = _client(monkeypatch)
    codes = [
        client.post("/api/_probe/write", headers=_via(f"2001:db8:1:2::{n:x}")).status_code
        for n in range(1, 301)
    ]
    assert codes[:LIMIT] == [200] * LIMIT
    assert set(codes[LIMIT:]) == {429}


def test_another_ipv6_prefix_has_its_own_bucket(monkeypatch):
    client = _client(monkeypatch)
    _fill(client, _via("2001:db8:1:2::1"))
    assert client.post("/api/_probe/write", headers=_via("2001:db8:1:3::1")).status_code == 200
    assert client.post("/api/_probe/write", headers=_via("2001:db8:1:2::ffff")).status_code == 429


def test_an_ipv4_mapped_ipv6_address_counts_as_its_ipv4(monkeypatch):
    client = _client(monkeypatch)
    _fill(client, _via("203.0.113.7"))
    assert client.post("/api/_probe/write", headers=_via("::ffff:203.0.113.7")).status_code == 429


def test_ipv4_keeps_one_bucket_per_address(monkeypatch):
    client = _client(monkeypatch)
    _fill(client, _via("203.0.113.7"))
    assert client.post("/api/_probe/write", headers=_via("203.0.113.8")).status_code == 200


def test_outside_hosted_mode_an_ipv6_peer_is_still_counted_by_its_own_address():
    assert middleware.bucket_key("2001:db8:1:2::1", hosted=False) == "2001:db8:1:2::1"
    assert middleware.bucket_key("2001:db8:1:2::1", hosted=True) == "2001:db8:1:2::/64"
    assert middleware.bucket_key("203.0.113.7", hosted=True) == "203.0.113.7"


def test_the_bucket_store_never_holds_more_than_its_cap(monkeypatch):
    monkeypatch.setattr(middleware, "MAX_BUCKETS", 5)
    mw = middleware.ApiPlatformMiddleware(None)
    for n in range(50):
        mw._rate_limited({"client": (f"198.51.100.{n}", 0)})
        assert len(mw._recent) <= 5


def test_the_cap_drops_the_least_recently_used_bucket_not_a_busy_one(monkeypatch):
    monkeypatch.setattr(middleware, "MAX_BUCKETS", 3)
    monkeypatch.setattr(middleware, "MAX_BODY_REQUESTS", 2)
    mw = middleware.ApiPlatformMiddleware(None)
    busy = {"client": ("198.51.100.1", 0)}
    for n in range(2, 10):
        mw._rate_limited(busy)
        mw._rate_limited({"client": (f"198.51.100.{n}", 0)})
    assert mw._rate_limited(busy) is True  # still counted: it was never the oldest


def test_idle_buckets_are_dropped_once_their_window_has_passed(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(middleware.time, "monotonic", lambda: now[0])
    mw = middleware.ApiPlatformMiddleware(None)
    for n in range(20):
        mw._rate_limited({"client": (f"198.51.100.{n}", 0)})
    assert len(mw._recent) == 20
    now[0] += middleware.BODY_WINDOW_SECONDS + 1
    mw._rate_limited({"client": ("203.0.113.1", 0)})
    assert list(mw._recent) == ["203.0.113.1"]
