"""Lane HFIX-FU, item 6 (democloud N1): no redirect to http in hosted mode.

FastAPI answers `GET /api/admin/health/` with 307 to the same path without the slash, built from
the API's own view of the request: plain http and the Cloud Run host. Behind the Pages Function
that sends the browser off the site, over http. In hosted mode slash redirects are off. The
desktop keeps them.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers

SLASH_PATHS = ("/api/admin/health/", "/api/securities/", "/api/me/")


@pytest.fixture
def app_for(monkeypatch):
    def build(*, hosted: bool):
        monkeypatch.delenv(config.HOSTED_ENV, raising=False)
        if hosted:
            monkeypatch.setenv(config.HOSTED_ENV, "1")
            monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
        return TestClient(
            create_app(extra_routers=service_routers()),
            follow_redirects=False,
            raise_server_exceptions=False,
        )

    return build


@pytest.mark.parametrize("path", SLASH_PATHS)
def test_in_hosted_mode_a_trailing_slash_does_not_redirect_to_http(app_for, path):
    got = app_for(hosted=True).get(path)
    location = got.headers.get("location", "")
    assert not location.startswith("http://"), location
    assert got.status_code not in (301, 302, 307, 308)
    assert "location" not in got.headers


@pytest.mark.parametrize("path", SLASH_PATHS)
def test_outside_hosted_mode_the_slash_redirect_is_unchanged(app_for, path):
    got = app_for(hosted=False).get(path)
    assert got.status_code == 307
    assert got.headers["location"].endswith(path.rstrip("/"))


def test_the_web_app_never_calls_an_api_path_with_a_trailing_slash():
    """The web's own API paths come from the generated schema: none ends in a slash."""
    import json

    from tests.security.coverage_table import REPO_ROOT

    spec = json.loads((REPO_ROOT / "web" / "src" / "api" / "openapi.json").read_text("utf-8"))
    assert [p for p in spec["paths"] if p.endswith("/") and p != "/"] == []
