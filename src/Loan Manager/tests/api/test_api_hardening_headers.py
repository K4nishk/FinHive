"""Hardening headers (wave 4b, lane W-SEC; OWASP Top 10:2025 A02).

`Permissions-Policy` (camera, microphone, geolocation, payment and USB off),
`Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin` ride on
every API response (the headless `create_app` too) and on every page and file the desktop's
`create_embedded_app` serves. The Content-Security-Policy is not touched by this lane, and a test
here pins it to its exact text.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, create_embedded_app
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
SAME_ORIGIN = "same-origin"

# The CSP as it stood at 5583fbd, character for character: this lane does not change it.
CSP_AT_BASE = (
    "default-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; "
    "style-src 'self'; style-src-elem 'self' 'unsafe-inline'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


@pytest.fixture
def desktop_container():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    container.start_metrics()
    yield container
    container.shutdown()


@pytest.fixture
def dist(tmp_path) -> Path:
    root = tmp_path / "web" / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>FinHive</title><div id=root></div>")
    (root / "assets" / "app.js").write_text("console.log(1)")
    (root / "assets" / "mark.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    return root


@pytest.fixture
def headless(desktop_container):
    return TestClient(create_app(desktop_container), raise_server_exceptions=False)


@pytest.fixture
def served(desktop_container, dist):
    app = create_embedded_app(desktop_container, web_dist=dist)
    return TestClient(app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False)


def _hardened(response) -> None:
    assert response.headers.get("permissions-policy") == PERMISSIONS_POLICY
    assert response.headers.get("cross-origin-opener-policy") == SAME_ORIGIN
    assert response.headers.get("cross-origin-resource-policy") == SAME_ORIGIN


def test_the_permissions_policy_turns_off_camera_microphone_location_payment_and_usb():
    for feature in ("camera", "microphone", "geolocation", "payment", "usb"):
        assert f"{feature}=()" in PERMISSIONS_POLICY.split(", ")


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/api/admin/health", 200),
        ("GET", "/api/me", 401),
        ("GET", "/api/nope", 404),
        ("POST", "/api/me", 405),
    ],
)
def test_every_headless_api_response_carries_the_three_hardening_headers(
    headless, method, path, status
):
    got = headless.request(method, path)
    assert got.status_code == status
    _hardened(got)


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/", 200),
        ("GET", "/securities", 200),
        ("GET", "/assets/app.js", 200),
        ("GET", "/assets/mark.svg", 200),
        ("HEAD", "/", 200),
        ("GET", "/assets/gone.js", 404),
        ("GET", "/%2e%2e/secret.txt", 404),
        ("POST", "/", 405),
        ("GET", "/api/admin/health", 200),
        ("GET", "/api/me", 401),
        ("GET", "/api/nope", 404),
        ("POST", "/api/me", 405),
    ],
)
def test_every_page_file_and_api_answer_of_the_desktop_carries_the_three_hardening_headers(
    served, method, path, status
):
    got = served.request(method, path)
    assert got.status_code == status
    _hardened(got)


def test_the_page_that_is_not_built_carries_them_too(desktop_container, tmp_path):
    client = TestClient(
        create_embedded_app(desktop_container, web_dist=tmp_path / "nowhere"),
        base_url="http://127.0.0.1:8765",
        raise_server_exceptions=False,
    )
    got = client.get("/")
    assert got.status_code == 503
    _hardened(got)


def test_the_content_security_policy_is_exactly_what_it_was(served):
    assert served.get("/").headers["content-security-policy"] == CSP_AT_BASE
    assert served.get("/assets/mark.svg").headers["content-security-policy"] == CSP_AT_BASE
