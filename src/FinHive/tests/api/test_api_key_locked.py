"""The locked start and the setup gate (lane KEY item 4; Q212 to Q214).

A saved key place without the key: the web service starts, serves the page and two key routes,
answers 423 everywhere else, and opens no ledger. A key with no place yet: a signed-in person
reaches only what giving it one needs. Real Container, real local sign-in, throwaway ledger.
"""

from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace

import finhive_app.api.app as app_module
import finhive_app.web_service as web_service
import httpx
import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.api.key_gate import KeyGateApp
from finhive_app.api.lifecycle import StartupError, start_runtime
from finhive_app.container import Container
from finhive_app.embedded_api import bind_loopback
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.security import key_location
from finhive_app.infrastructure.security.key_store import FolderKeyStore, LocalKeyFile
from sqlalchemy import text

from tests.api import test_api_account_passwords as _passwords
from tests.api.test_api_account_passwords import OWNER, _auth, _token
from tests.security import api_guards as g
from tests.unit.infrastructure.test_key_rotation import _write_rows

stack = _passwords.stack

PORT = 8000
BASE = f"http://127.0.0.1:{PORT}"
PAGE = {"X-FinHive-Session": "cookie", "Origin": BASE}
OPEN_WHILE_LOCKED = {("GET", "/api/key/state"), ("POST", "/api/key/look-again")}


@pytest.fixture(autouse=True)
def _no_key_in_the_environment(monkeypatch):
    for name in ("FINHIVE_KEY_VERSION", "FINHIVE_MASTER_KEY_V1", "FINHIVE_MASTER_KEY_V2"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(config.DATABASE_URL_ENV, raising=False)  # as in the account key tests


@pytest.fixture
def web_dist(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>FinHive</title>", encoding="utf-8")
    return dist


def _ledger_with_a_security() -> None:
    engine = DatabaseSession.get_engine()
    _write_rows(engine)
    with engine.begin() as conn:  # the helper's reference is not one the app can read back
        for table in ("securities", "security_history"):
            conn.execute(text(f"UPDATE {table} SET reference_id = '2026_12_001'"))  # noqa: S608


def _move_the_key_away(folder) -> None:
    store = FolderKeyStore(folder)
    store.write(LocalKeyFile(config.KEY_FILE).read())
    key_location.save(config.key_location_file(), key_location.KeyLocation("folder", str(folder)))
    config.KEY_FILE.unlink()


def _rename(old, new) -> None:
    """Windows refuses to rename a folder while a file in it is being read, and the lock looks at
    the key file again and again. A handle that is never closed still fails, after 5 seconds."""
    end = time.monotonic() + 5
    while True:
        try:
            old.rename(new)
            return
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.005)


@pytest.fixture
def drive(tmp_path):
    """A ledger with a security in it whose key has moved to a pretend drive; `drive.unplug()`."""
    DatabaseSession.initialize(config.DB_PATH)
    built = Container()
    built.get_key_ring()
    _ledger_with_a_security()
    built.shutdown()
    root = tmp_path / "pendrive"
    _move_the_key_away(root / "FinHive key")
    away = tmp_path / "in-a-drawer"
    return SimpleNamespace(
        folder=root / "FinHive key",
        unplug=lambda: _rename(root, away),
        plug=lambda: _rename(away, root),
    )


@pytest.fixture
def opened(monkeypatch):
    """Records every time a ledger is opened."""
    calls: list[int] = []
    real = DatabaseSession.initialize.__func__

    def initialize(cls, db_path=None):
        calls.append(1)
        return real(cls, db_path)

    monkeypatch.setattr(DatabaseSession, "initialize", classmethod(initialize))
    return calls


@pytest.fixture
def claimed():
    from finhive_app.infrastructure import single_instance

    single_instance.claim_for_process(config.DATA_DIR)
    yield
    single_instance.release_for_process()


def _gate(web_dist=None, open_ledger=None) -> KeyGateApp:
    gate = KeyGateApp(
        open_ledger=open_ledger or web_service.start_up, port=PORT, web_dist=web_dist
    )
    gate.start()
    return gate


def _client(gate) -> TestClient:
    return TestClient(
        gate, base_url=BASE, raise_server_exceptions=False, client=("127.0.0.1", 50000)
    )


def _said(answer) -> dict:
    """The answer without what is empty or off."""
    return {k: v for k, v in answer.json().items() if v and k != "idle_minutes"}


def _every_route() -> list[tuple[str, str]]:
    """Every method and path the OPEN app serves, from the app itself, so a route added by any
    later lane is walked here without being named."""
    app = create_app(SimpleNamespace(), extra_routers=service_routers())
    routes = [(m, g.fill_path(r.path_format)) for r in g.api_routes(app) for m in g.methods_of(r)]
    assert len(routes) > 40
    extras = ["/api", "/api/", "/api/openapi.json", "/api/docs", "/api/no-such-route"]
    return routes + [(m, p) for p in extras for m in ("GET", "POST", "PUT", "PATCH", "DELETE")]


# ---- locked ------------------------------------------------------------------------------------


def test_every_route_answers_423_while_locked(drive, opened, web_dist):
    drive.unplug()
    wrong = []
    for n, (method, path) in enumerate(_every_route()):
        if n % 25 == 0:  # a new service, so that the request limit (429) never answers first
            client = _client(_gate(web_dist))
        for headers in ({}, {"Authorization": "Bearer anything", **PAGE}):
            if (method, path) in OPEN_WHILE_LOCKED:
                continue
            got = client.request(method, path, headers=headers)
            if got.status_code != 423 or got.json()["code"] != "key_locked":
                wrong.append(f"{method} {path}: {got.status_code}")

    assert wrong == []
    assert opened == []  # and nothing above opened a ledger


def test_a_locked_start_serves_the_page_and_says_why_and_where(drive, web_dist):
    drive.unplug()
    client = _client(_gate(web_dist))

    assert "<title>FinHive</title>" in client.get("/").text
    state = client.get("/api/key/state")

    assert _said(state) == {
        "state": "locked",
        "reason": "missing",
        "saved_place": str(drive.folder),
    }
    assert state.headers["cache-control"] == "no-store"


def test_a_locked_start_runs_no_job_and_writes_nothing(drive, monkeypatch):
    drive.unplug()
    purged: list[int] = []
    monkeypatch.setattr(app_module, "purge_expired", lambda container: purged.append(1))
    before = config.DB_PATH.read_bytes()

    with _client(_gate()) as client:
        client.get("/api/key/state")
        client.post("/api/key/look-again", headers=PAGE)

    assert purged == []
    assert config.DB_PATH.read_bytes() == before
    assert not config.KEY_FILE.exists() and not drive.folder.exists()


def test_another_host_name_is_refused_while_locked(drive):
    drive.unplug()
    got = _client(_gate()).get("/api/key/state", headers={"Host": "finhive.example"})

    assert got.status_code == 400


def test_look_again_opens_the_ledger_without_a_restart(drive, opened, claimed):
    drive.unplug()
    gate = _gate()
    try:
        with _client(gate) as client:
            still = client.post("/api/key/look-again", headers=PAGE)
            assert still.json()["state"] == "locked" and opened == []
            drive.plug()

            found = client.post("/api/key/look-again", headers=PAGE)

            assert _said(found) == {"state": "open", "can_lock": True}
            assert opened == [1]
            assert client.get("/api/admin/health").status_code == 200
            assert client.get("/api/securities").status_code == 401  # the real app now
            assert client.get("/api/key/state").json()["state"] == "open"
            # The key is in memory: the drive may be taken out again.
            drive.unplug()
            assert client.get("/api/key/state").json()["state"] == "open"
            assert gate.container.get_key_ring().current_version == 1
    finally:
        gate.close()


def test_the_purge_starts_at_the_unlock_and_stops_with_the_service(drive, monkeypatch, claimed):
    drive.unplug()
    ran = threading.Event()
    monkeypatch.setattr(app_module, "purge_expired", lambda container: ran.set())
    gate = _gate()
    try:
        with _client(gate) as client:
            assert not ran.is_set()
            drive.plug()
            client.post("/api/key/look-again", headers=PAGE)
            assert ran.wait(5)
    finally:
        gate.close()


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": BASE},
        {"X-FinHive-Session": "cookie", "Origin": "https://evil.example"},
    ],
    ids=["no-headers", "no-session-header", "another-origin"],
)
def test_look_again_is_refused_unless_it_comes_from_this_page(drive, opened, claimed, headers):
    drive.unplug()
    gate = _gate()
    drive.plug()
    try:
        got = _client(gate).post("/api/key/look-again", headers=headers)

        assert got.status_code == 403
        assert opened == []
    finally:
        gate.close()  # were it let through, the ledger would be open


def test_a_start_that_fails_at_the_unlock_stays_locked_and_logs_no_path(drive, caplog, tmp_path):
    drive.unplug()

    def broken():
        raise StartupError(f"could not read {tmp_path}")

    client = _client(_gate(open_ledger=broken))
    drive.plug()
    with caplog.at_level(logging.DEBUG):
        got = client.post("/api/key/look-again", headers=PAGE)

    assert _said(got) == {
        "state": "locked",
        "reason": "start_failed",
        "saved_place": str(drive.folder),
    }
    assert client.get("/api/securities").status_code == 423
    assert str(tmp_path) not in caplog.text


def test_a_start_up_job_that_fails_at_the_unlock_stays_locked_and_closes_the_ledger(
    drive, monkeypatch, claimed
):
    drive.unplug()
    closed: list[int] = []
    real_shutdown = Container.shutdown

    def shutdown(self):
        closed.append(1)
        real_shutdown(self)

    def broken(_container):
        raise RuntimeError("purge failed")

    monkeypatch.setattr(Container, "shutdown", shutdown)
    monkeypatch.setattr(app_module, "purge_expired", broken)
    gate = _gate()
    try:
        with _client(gate) as client:
            drive.plug()
            got = client.post("/api/key/look-again", headers=PAGE)

            assert got.status_code == 200, got.text
            assert got.json()["reason"] == "start_failed"
            assert client.get("/api/securities").status_code == 423
            assert gate.container is None and closed == [1]
    finally:
        gate.close()


def test_the_start_up_of_any_other_host_refuses_without_opening_the_ledger(drive, opened):
    drive.unplug()

    with pytest.raises(StartupError, match="not at its saved place"):
        start_runtime(SimpleNamespace(state=SimpleNamespace()))

    assert opened == []


def test_the_web_service_starts_locked(drive, opened, monkeypatch, capsys):
    drive.unplug()
    real_run = web_service.WebService.run

    running = []

    def run(self):
        running.append(self)
        real_run(self)

    monkeypatch.setattr(web_service.WebService, "run", run)
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("opened while locked"))

    # The browser opens last, once it serves: stop then, not after a fixed wait (a busy machine).
    stop = lambda url: running[0].stop()  # noqa: E731
    assert web_service.main(["--open-browser"], port=0, open_url=stop) == 0
    assert web_service.LOCKED_MESSAGE in capsys.readouterr().out
    assert opened == []


def test_a_running_locked_service_answers_as_finhive_and_unlocks_over_http(drive, claimed):
    drive.unplug()
    sock = bind_loopback(0)
    port = sock.getsockname()[1]
    gate = KeyGateApp(open_ledger=web_service.start_up, port=port)
    gate.start()
    ready = threading.Event()
    service = web_service.WebService(None, sock, on_started=ready.set, app=gate)
    thread = threading.Thread(target=service.run, name="test-locked-service")
    thread.start()
    url = f"http://127.0.0.1:{port}"
    try:
        assert ready.wait(15)
        assert web_service.finhive_answers(port)
        drive.plug()
        headers = {"X-FinHive-Session": "cookie", "Origin": url}
        got = httpx.post(f"{url}/api/key/look-again", headers=headers, timeout=30)
        assert got.json()["state"] == "open"
        assert httpx.get(f"{url}/api/admin/health", timeout=10).status_code == 200
    finally:
        service.stop()
        thread.join(15)
        gate.close()
    assert not thread.is_alive()


def test_another_423_on_the_port_is_not_finhive():
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Locked(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(423)
            self.end_headers()
            self.wfile.write(b'{"code": "something_else"}')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Locked)
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    try:
        assert web_service.finhive_answers(server.server_address[1]) is False
    finally:
        thread.join(5)
        server.server_close()


# ---- the setup gate ----------------------------------------------------------------------------


@pytest.fixture
def setup(stack):
    """A running FinHive whose key is still the data folder's file, and the owner signed in."""
    stack.container.get_key_ring()
    _ledger_with_a_security()
    gate = _gate(open_ledger=lambda: (stack.container, False))
    client = _client(gate)
    return SimpleNamespace(stack=stack, client=client, owner=_auth(_token(stack, OWNER)))


def _allowed_before_the_key_has_a_place(method: str, path: str) -> bool:
    return (method, path) in {
        ("GET", "/api/me"),
        ("GET", "/api/admin/health"),
        ("GET", "/api/account"),
        ("GET", "/api/account/key"),
        ("GET", "/api/key"),
        ("POST", "/api/account/key/backup"),
    } or path.startswith(("/api/auth/", "/api/key/"))


def test_a_signed_in_person_reaches_no_data_until_the_key_has_a_place(setup):
    reached = []
    for method, path in _every_route():
        if _allowed_before_the_key_has_a_place(method, path):
            continue
        got = setup.client.request(method, path, headers=setup.owner)
        if got.status_code != 423 or got.json()["code"] != "key_setup_required":
            reached.append(f"{method} {path}: {got.status_code}")

    assert reached == []


def test_the_setup_step_itself_can_sign_in_and_back_up_the_key(setup):
    client = setup.client
    assert client.get("/api/key/state").json()["state"] == "setup"
    assert client.get("/api/me", headers=setup.owner).status_code == 200
    assert client.get("/api/account", headers=setup.owner).status_code == 200
    backup = client.post(
        "/api/account/key/backup",
        headers=setup.owner,
        json={"current_password": setup.stack.passwords[OWNER]},
    )
    assert backup.status_code == 200, backup.text
    # No bearer token: the route answers for itself (401 here; a first-account route may pass).
    assert client.get("/api/securities").status_code == 401


@pytest.mark.parametrize("how", ["a saved place", "a key from the environment"])
def test_there_is_no_gate_once_the_key_is_elsewhere(setup, tmp_path, monkeypatch, how):
    if how == "a saved place":
        _move_the_key_away(tmp_path / "drive" / "key")
    else:
        monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")

    assert setup.client.get("/api/key/state").json()["state"] == "open"
    assert setup.client.get("/api/securities", headers=setup.owner).status_code == 200


def test_there_is_no_gate_for_a_sign_in_that_is_not_finhives_own(setup, monkeypatch):
    provider = setup.stack.container.identity_provider()
    monkeypatch.setattr(provider, "name", "supabase", raising=False)

    assert setup.client.get("/api/key/state").json()["state"] == "open"


def test_hosted_mode_has_no_key_routes(monkeypatch):
    local = [r.prefix for r in service_routers()]
    monkeypatch.setenv("FINHIVE_HOSTED", "1")

    assert "/api/key" in local
    assert "/api/key" not in [r.prefix for r in service_routers()]


def test_an_app_without_a_gate_says_open(stack):
    got = TestClient(create_app(stack.container, extra_routers=service_routers())).get(
        "/api/key/state"
    )

    assert _said(got) == {"state": "open"}
