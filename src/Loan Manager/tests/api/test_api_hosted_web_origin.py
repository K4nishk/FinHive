"""Lane DEMO-CLOUD, slice 3 (H1 threats T1 and T2): the web origin behind the Pages Function.

The browser's origin is `https://<project>.pages.dev`. The Function calls `API_ORIGIN`, so the API
sees the Cloud Run host in `Host`, plain http, and the browser's own `Origin`. Checked here:
- the headless app (`create_app`, what the Dockerfile's uvicorn can serve) has the T1 Host guard in
  hosted mode, and fails closed with no list;
- the Host the Function sends passes the guard when it is listed;
- the Content-Security-Policy of the pages the API serves keeps `connect-src 'self'`: behind the
  Function every call is same-origin, so nothing needs widening;
- the cookie-mode `Origin` check and the cookie's `Secure` flag follow `FINHIVE_PUBLIC_ORIGIN`
  (hosted mode only), because the API never sees the browser's https origin itself.
"""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import static_web
from loan_manager.api.app import create_app, create_embedded_app, service_routers

CLOUD_RUN_HOST = "finhive-api-abc123-el.a.run.app"
PAGES = "https://finhive-demo.pages.dev"
PASSWORD = "Demo-Cloud-Pass-2026"  # noqa: S105 - a fake password in a test
KEY = base64.b64encode(b"\x51" * 32).decode()
HEALTH = "/api/admin/health"
TOKEN = "/api/auth/token"  # noqa: S105 - a URL path
COOKIE_MODE = {"X-FinHive-Session": "cookie"}
SIGN_IN = {"email": "owner@finhive.local", "password": PASSWORD}


@pytest.fixture
def env(monkeypatch):
    for name in (
        config.HOSTED_ENV,
        config.ALLOWED_HOSTS_ENV,
        config.GO_LIVE_ENV,
        config.PROXY_KEY_ENV,
        "FINHIVE_PUBLIC_ORIGIN",
        "FINHIVE_DEMO_EPHEMERAL",
        "FINHIVE_DEMO_PASSWORD",
        "FINHIVE_KEY_VERSION",
        "FINHIVE_MASTER_KEY_V1",
    ):
        monkeypatch.delenv(name, raising=False)

    def set_up(**values: str | None) -> None:
        for name, value in values.items():
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)

    return set_up


def _demo_cloud(env, **extra: str | None) -> None:
    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=CLOUD_RUN_HOST,
        FINHIVE_PROXY_KEY="k" * 20,
        FINHIVE_DEMO_EPHEMERAL="1",
        FINHIVE_DEMO_PASSWORD=PASSWORD,
        FINHIVE_KEY_VERSION="1",
        FINHIVE_MASTER_KEY_V1=KEY,
        **extra,
    )


def _headless() -> TestClient:
    app = create_app(extra_routers=service_routers())
    return TestClient(app, base_url=f"http://{CLOUD_RUN_HOST}", raise_server_exceptions=False)


# ---- T1: the Host guard on the headless app --------------------------------------------------


def test_the_headless_app_in_hosted_mode_answers_the_listed_host_only(env):
    env(FINHIVE_HOSTED="1", FINHIVE_ALLOWED_HOSTS=f"{CLOUD_RUN_HOST}, other.example")
    app = create_app()
    listed = TestClient(app, base_url=f"http://{CLOUD_RUN_HOST}").get(HEALTH)
    assert listed.status_code == 200
    unlisted = TestClient(app, base_url="http://attacker.example").get(HEALTH)
    assert unlisted.status_code == 400
    assert unlisted.json()["code"] == "bad_host"
    assert "ledger_revision" not in unlisted.text
    assert TestClient(app, base_url="http://127.0.0.1:8765").get(HEALTH).status_code == 400


def test_the_headless_app_in_hosted_mode_with_no_list_answers_no_host(env):
    env(FINHIVE_HOSTED="1")
    app = create_app()
    assert TestClient(app, base_url=f"http://{CLOUD_RUN_HOST}").get(HEALTH).status_code == 400
    assert TestClient(app, base_url="http://127.0.0.1:8765").get(HEALTH).status_code == 400


def test_the_headless_app_outside_hosted_mode_has_no_host_guard(env):
    env(FINHIVE_ALLOWED_HOSTS="only.example")  # hosted mode off: the list is not read
    other = TestClient(create_app(), base_url="http://anything.example")
    assert other.get(HEALTH).status_code == 200


# ---- the CSP behind the proxy ----------------------------------------------------------------


def test_the_pages_the_api_serves_keep_connect_src_self_so_the_function_needs_no_widening(
    env, tmp_path
):
    from loan_manager.container import Container
    from loan_manager.infrastructure.database.session import DatabaseSession

    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=CLOUD_RUN_HOST,
        FINHIVE_KEY_VERSION="1",
        FINHIVE_MASTER_KEY_V1=KEY,  # hosted mode takes its key from the environment
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    container.start_metrics()
    try:
        app = create_embedded_app(container, web_dist=dist)
        page = TestClient(app, base_url=f"http://{CLOUD_RUN_HOST}").get("/")
    finally:
        container.shutdown()
    assert page.status_code == 200
    policy = page.headers["Content-Security-Policy"]
    assert policy == static_web.CONTENT_SECURITY_POLICY
    directives = {part.split()[0]: part.split()[1:] for part in policy.split("; ")}
    assert directives["connect-src"] == ["'self'"]  # /api is same-origin through the Function
    assert directives["default-src"] == ["'self'"]
    assert "pages.dev" not in policy and "run.app" not in policy and "*" not in policy


# ---- T2: cookie mode behind the Function -----------------------------------------------------


@pytest.mark.sqlite_only("the ephemeral demo start seeds a ledger file on the container's disk; Postgres has none")
def test_without_a_public_origin_the_pages_origin_is_refused_as_cross_site(env):
    _demo_cloud(env)  # what the API did before this slice: it compares Origin with its own Host
    with _headless() as client:
        refused = client.post(TOKEN, json=SIGN_IN, headers={**COOKIE_MODE, "Origin": PAGES})
    assert refused.status_code == 403
    assert refused.json()["code"] == "cross_site_refused"


@pytest.mark.sqlite_only("the ephemeral demo start seeds a ledger file on the container's disk; Postgres has none")
def test_with_the_public_origin_the_pages_origin_signs_in_and_the_cookie_is_secure(env):
    _demo_cloud(env, FINHIVE_PUBLIC_ORIGIN=PAGES)
    with _headless() as client:
        got = client.post(TOKEN, json=SIGN_IN, headers={**COOKIE_MODE, "Origin": PAGES})
    assert got.status_code == 200
    cookie = got.headers["set-cookie"].lower()
    assert "finhive_refresh=" in cookie
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie


@pytest.mark.sqlite_only("the ephemeral demo start seeds a ledger file on the container's disk; Postgres has none")
def test_with_the_public_origin_another_origin_is_still_refused(env):
    _demo_cloud(env, FINHIVE_PUBLIC_ORIGIN=PAGES)
    with _headless() as client:
        for origin in ("https://evil.example", f"http://{CLOUD_RUN_HOST}", "http://finhive-demo.pages.dev"):
            got = client.post(TOKEN, json=SIGN_IN, headers={**COOKIE_MODE, "Origin": origin})
            assert got.status_code == 403, origin


def test_the_public_origin_does_nothing_outside_hosted_mode(env):
    env(FINHIVE_PUBLIC_ORIGIN=PAGES)
    assert config.public_origin() is None


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "finhive-demo.pages.dev", "ftp://x.example", "https://x.example/path",
     "https://x.example?q=1", "javascript:alert(1)", "http://x.example", "https://"],
)
def test_a_public_origin_that_is_not_an_https_origin_is_not_used(raw):
    assert config.public_origin({"FINHIVE_HOSTED": "1", "FINHIVE_PUBLIC_ORIGIN": raw}) is None


def test_the_public_origin_is_one_lower_case_origin():
    got = config.public_origin(
        {"FINHIVE_HOSTED": "1", "FINHIVE_PUBLIC_ORIGIN": " HTTPS://Finhive-Demo.Pages.Dev/ "}
    )
    assert got == PAGES
