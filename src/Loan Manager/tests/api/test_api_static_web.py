"""The desktop's API serves the built web app (wave 4b, lane 4b-1; Q95).

`create_embedded_app` answers every GET or HEAD outside `/api/` from the `web/dist` folder: files
with their content type, the single-page fallback, a strict Content-Security-Policy on HTML, no way
out of the folder, and a plain page when nothing is built. `create_app` serves none of it.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import static_web
from loan_manager.api.app import create_app, create_embedded_app
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

INDEX = (
    "<!doctype html><title>FinHive</title><div id=root></div>"
    "<script src=/assets/app.js></script>"
)
SECRET = "secret-outside-dist-7f3a"  # noqa: S105 - a marker the tests look for, not a credential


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
    (root / "index.html").write_text(INDEX)
    (root / "assets" / "app.js").write_text("console.log(1)")
    (root / "assets" / "app.css").write_text("body{margin:0}")
    (root / "assets" / "mark.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (root / "assets" / "font.woff2").write_bytes(b"wOF2")
    (root / "assets" / "blob.xyz").write_bytes(b"\x00\x01")
    (tmp_path / "web" / "secret.txt").write_text(SECRET)
    return root


@pytest.fixture
def served(desktop_container, dist):
    app = create_embedded_app(desktop_container, web_dist=dist)
    return TestClient(app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False)


def _directives(policy: str) -> dict[str, str]:
    out = {}
    for part in policy.split(";"):
        name, _, value = part.strip().partition(" ")
        out[name] = value
    return out


# --- what is served --------------------------------------------------------------------------


def test_the_root_is_index_html_with_a_strict_content_security_policy(served):
    got = served.get("/")
    assert got.status_code == 200 and got.text == INDEX
    assert got.headers["content-type"] == "text/html; charset=utf-8"
    policy = _directives(got.headers["content-security-policy"])
    assert policy.get("default-src") == "'self'"
    assert policy.get("script-src") == "'self'"
    assert policy.get("connect-src") == "'self'"
    assert policy.get("img-src") == "'self' data:"
    assert policy.get("object-src") == "'none'"
    assert policy.get("base-uri") == "'none'"
    assert policy.get("frame-ancestors") == "'none'"
    assert "unsafe-eval" not in got.headers["content-security-policy"]
    # styles: `<style>` elements may be inline (a real browser showed the grid and toast libraries
    # need it); style attributes and script may not
    assert policy.get("style-src") == "'self'"
    assert policy.get("style-src-elem") == "'self' 'unsafe-inline'"
    assert "style-src-attr" not in policy
    assert "unsafe-inline" not in policy["script-src"] + policy["default-src"] + policy["style-src"]
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/assets/app.js", "text/javascript; charset=utf-8"),
        ("/assets/app.css", "text/css; charset=utf-8"),
        ("/assets/mark.svg", "image/svg+xml"),
        ("/assets/font.woff2", "font/woff2"),
        ("/assets/blob.xyz", "application/octet-stream"),
        ("/index.html", "text/html; charset=utf-8"),
    ],
)
def test_a_file_is_served_with_its_content_type_and_nosniff(served, path, content_type):
    got = served.get(path)
    assert got.status_code == 200
    assert got.headers["content-type"] == content_type
    assert got.headers["x-content-type-options"] == "nosniff"


def test_html_and_svg_carry_the_policy_and_scripts_and_styles_do_not(served):
    for path, has in (("/", True), ("/assets/mark.svg", True), ("/assets/app.js", False)):
        assert ("content-security-policy" in served.get(path).headers) is has, path


def test_a_client_route_gets_index_html(served):
    for path in ("/loans", "/loans/42/edit", "/loans/2026_01_001", "/no/such/page"):
        got = served.get(path)
        assert got.status_code == 200 and got.text == INDEX, path
        assert "content-security-policy" in got.headers


def test_a_missing_file_is_404_not_index_html(served):
    # A stale tab after a rebuild asks for `/assets/index-OLDHASH.js`; a browser asks for a favicon.
    # An HTML page in their place is a MIME error in the console, so they get a plain 404.
    for path in (
        "/assets/index-OLDHASH.js",
        "/assets/missing.css",
        "/assets/no-extension",
        "/assets",
        "/favicon.ico",
        "/loans/report.pdf",
    ):
        got = served.get(path)
        assert got.status_code == 404, path
        assert got.headers["content-type"].startswith("application/problem"), path
        assert got.json()["code"] == "not_found" and INDEX not in got.text, path
        assert got.headers["x-content-type-options"] == "nosniff", path


def test_head_answers_the_headers_and_no_body(served):
    got = served.head("/")
    assert got.status_code == 200 and got.content == b""
    assert "content-security-policy" in got.headers


def test_any_other_method_outside_the_api_is_405(served):
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        got = served.request(method, "/")
        assert got.status_code == 405 and got.headers["allow"] == "GET, HEAD"
        assert got.json()["code"] == "method_not_allowed"


# --- the API is untouched ----------------------------------------------------------------------


def test_an_unknown_api_path_keeps_its_json_404_for_every_method(served):
    for method in ("GET", "POST", "DELETE"):
        got = served.request(method, "/api/no-such-route")
        assert got.status_code == 404
        assert got.headers["content-type"].startswith("application/problem+json")
        assert got.json()["code"] == "not_found"
    bare = served.get("/api")
    assert bare.status_code == 404
    assert bare.headers["content-type"].startswith("application/problem")
    assert INDEX not in bare.text


def test_a_real_api_route_and_its_405_are_unchanged(served):
    assert served.get("/api/admin/health").status_code == 200
    wrong = served.post("/api/admin/health")
    assert wrong.status_code == 405 and wrong.json()["code"] == "method_not_allowed"


def test_the_host_guard_covers_the_pages_too(served):
    got = served.get("/", headers={"Host": "evil.example"})
    assert got.status_code == 400 and got.json()["code"] == "bad_host"
    assert INDEX not in got.text


def test_the_desktops_app_serves_no_swagger_page_or_openapi_route(served):
    # The Swagger page loads script from a CDN with no CSP and would share an origin with the
    # session cookie (review S2). Every method on these paths is the API's JSON 404.
    for path in ("/api/docs", "/api/redoc", "/api/openapi.json", "/api/docs/oauth2-redirect"):
        for method in ("GET", "HEAD"):
            got = served.request(method, path)
            assert got.status_code == 404, (method, path)
            assert "swagger" not in got.text.lower() and "cdn.jsdelivr" not in got.text


def test_the_headless_app_still_has_its_docs(desktop_container):
    from loan_manager.api.app import service_routers

    client = TestClient(
        create_app(desktop_container, extra_routers=service_routers()),
        raise_server_exceptions=False,
    )
    assert client.get("/api/docs").status_code == 200
    assert client.get("/api/openapi.json").status_code == 200


def test_the_headless_app_serves_no_web_app(desktop_container):
    from loan_manager.api.app import service_routers

    app = create_app(desktop_container, extra_routers=service_routers())
    got = TestClient(app, raise_server_exceptions=False).get("/")
    assert got.status_code == 404 and got.headers["content-type"].startswith("application/problem")


# --- nothing outside the folder -----------------------------------------------------------------


def _asgi_get(app, path: str) -> tuple[int, bytes]:
    """One GET straight to the app with `path` exactly as given (an HTTP client may tidy it)."""
    sent: list[dict] = []

    asked = False

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(3600)  # a file response listens for a disconnect: never answer it
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8765")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8765),
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body


@pytest.mark.parametrize(
    "path",
    [
        "/../secret.txt",
        "/assets/../../secret.txt",
        "/assets/../../../../../../etc/passwd",
        "/..\\secret.txt",
        "/assets/..\\..\\secret.txt",
        "/C:/Windows/win.ini",
        "/assets/app.js\x00.png",
    ],
)
def test_a_path_that_leaves_the_folder_is_404_and_reveals_nothing(desktop_container, dist, path):
    app = create_embedded_app(desktop_container, web_dist=dist)
    status, body = _asgi_get(app, path)
    assert status == 404, path
    assert SECRET.encode() not in body and b"root:" not in body and INDEX.encode() not in body


def test_an_encoded_traversal_through_a_real_client_is_not_served_either(served):
    for path in ("/%2e%2e/secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        got = served.get(path)
        assert SECRET not in got.text, path


@pytest.mark.skipif(sys.platform == "win32", reason="creating a symlink needs a privilege there")
def test_a_symlink_that_points_outside_the_folder_is_404(desktop_container, dist, tmp_path):
    (dist / "assets" / "link.txt").symlink_to(tmp_path / "web" / "secret.txt")
    app = create_embedded_app(desktop_container, web_dist=dist)
    status, body = _asgi_get(app, "/assets/link.txt")
    assert status == 404 and SECRET.encode() not in body


def test_a_file_that_resolves_outside_the_folder_is_404_on_every_platform(
    desktop_container, dist, tmp_path, monkeypatch
):
    """The inside check without a symlink, so it also runs on Windows (where making a symlink
    needs a privilege, and the test above skips). A file whose resolved path is outside the
    folder, as a symlink or a junction would make it, is refused."""
    outside = tmp_path / "web" / "secret.txt"
    (dist / "assets" / "link.txt").write_text("decoy")
    real_resolve = type(dist).resolve

    def resolve(self, strict=False):
        return outside if self.name == "link.txt" else real_resolve(self, strict=strict)

    monkeypatch.setattr(type(dist), "resolve", resolve)
    app = create_embedded_app(desktop_container, web_dist=dist)
    status, body = _asgi_get(app, "/assets/link.txt")
    assert status == 404 and SECRET.encode() not in body


# --- nothing built ------------------------------------------------------------------------------


def test_with_no_build_the_root_says_so_and_the_api_keeps_running(desktop_container, tmp_path):
    missing = tmp_path / "nowhere" / "dist"
    client = TestClient(
        create_embedded_app(desktop_container, web_dist=missing),
        base_url="http://127.0.0.1:8765",
        raise_server_exceptions=False,
    )
    got = client.get("/")
    assert got.status_code == 503
    assert got.headers["content-type"].startswith("text/plain")
    assert "not built" in got.text
    assert str(tmp_path) not in got.text  # no folder name
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["cache-control"] == "no-store"
    assert got.headers["referrer-policy"] == "no-referrer"
    assert client.get("/anything/else").status_code == 503
    assert client.get("/api/admin/health").status_code == 200


def test_a_folder_with_no_index_counts_as_not_built(desktop_container, tmp_path):
    empty = tmp_path / "dist"
    empty.mkdir()
    client = TestClient(
        create_embedded_app(desktop_container, web_dist=empty),
        base_url="http://127.0.0.1:8765",
        raise_server_exceptions=False,
    )
    assert client.get("/").status_code == 503


def test_a_build_made_after_the_start_is_served_without_a_restart(desktop_container, tmp_path):
    later = tmp_path / "dist"
    client = TestClient(
        create_embedded_app(desktop_container, web_dist=later),
        base_url="http://127.0.0.1:8765",
        raise_server_exceptions=False,
    )
    assert client.get("/").status_code == 503
    later.mkdir()
    (later / "index.html").write_text(INDEX)
    assert client.get("/").text == INDEX


# --- where the build is looked for ----------------------------------------------------------------


def test_the_build_folder_is_the_env_override_else_web_dist_at_the_repository_root(
    monkeypatch, tmp_path
):
    monkeypatch.delenv(static_web.WEB_DIST_ENV, raising=False)
    default = static_web.default_web_dist()
    assert default.parts[-2:] == ("web", "dist")
    assert default.parent.is_dir()  # <repo>/web exists in this tree
    monkeypatch.setenv(static_web.WEB_DIST_ENV, str(tmp_path / "elsewhere"))
    assert static_web.default_web_dist() == tmp_path / "elsewhere"


# --- the desktop's status bar ---------------------------------------------------------------------


def test_the_status_bar_shows_the_web_address_when_the_api_starts(
    qtbot, desktop_container, monkeypatch
):
    import httpx
    import loan_manager.main as desktop
    from PySide6.QtWidgets import QLabel, QMainWindow

    monkeypatch.setenv("FINHIVE_SELFCHECK", "1")  # a free port, never the real 8765
    monkeypatch.setenv("FINHIVE_DATA_DIR", str(config.DATA_DIR))
    window = QMainWindow()
    qtbot.addWidget(window)

    started = desktop.start_web_api(desktop_container, window)
    try:
        assert started is not None and started.wait_started()
        labels = [w.text() for w in window.statusBar().findChildren(QLabel)]
        address = f"http://127.0.0.1:{started.port}/"
        assert labels == [f"Web app: {address}"]
        assert httpx.get(address, timeout=10).status_code in (200, 503)  # the address answers
    finally:
        if started is not None:
            started.stop()


def test_a_failed_start_shows_no_web_address(qtbot, desktop_container, monkeypatch):
    import socket

    import loan_manager.api.app as api_app
    import loan_manager.main as desktop
    from PySide6.QtWidgets import QLabel, QMainWindow

    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        monkeypatch.setattr(api_app, "LOCAL_PORT", holder.getsockname()[1])
        window = QMainWindow()
        qtbot.addWidget(window)
        assert desktop.start_web_api(desktop_container, window) is None

    labels = [w.text() for w in window.statusBar().findChildren(QLabel)]
    assert not any("Web app" in text for text in labels)
