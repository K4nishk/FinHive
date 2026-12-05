"""Wave 4, lane W4-0 (decisions Q9 and Q84): the API inside the desktop process.

The desktop hosts the HTTP API on 127.0.0.1:8765 from a background thread, built from its own
Container. These tests use the real uvicorn and the real Container on a throwaway ledger (conftest
has already pointed every data path at tmp_path), on a free loopback port instead of 8765.
"""

from __future__ import annotations

import logging
import socket
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import loan_manager.api.app as api_app
import loan_manager.embedded_api as lifecycle
import loan_manager.main as desktop
import pytest
from loan_manager import config
from loan_manager.api.app import create_embedded_app
from loan_manager.container import Container
from loan_manager.embedded_api import EmbeddedApi, port_in_use_message
from loan_manager.infrastructure.database.session import DatabaseSession


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def desktop_container():
    """A Container as `main.py` has it after steps 1 to 4: ledger open, upgraded, metrics on."""
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    container.start_metrics()
    yield container
    container.shutdown()


@pytest.fixture
def api(desktop_container):
    started: list[EmbeddedApi] = []

    def make(**kwargs) -> EmbeddedApi:
        kwargs.setdefault("port", _free_port())
        built = EmbeddedApi(desktop_container, **kwargs)
        started.append(built)
        return built

    yield make
    for built in started:
        built.stop()


def _get(port: int, path: str) -> httpx.Response:
    return httpx.get(f"http://127.0.0.1:{port}{path}", timeout=10)


# ---- it serves, from the desktop's own Container ----------------------------------------------


def test_the_embedded_api_answers_health_with_the_ledgers_head_revision(api):
    server = api()

    assert server.start() == "started"
    assert server.wait_started()

    health = _get(server.port, "/api/admin/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["ledger_revision"] == "0009_who_asked_modified_decided"


def test_the_embedded_app_uses_the_desktops_container_and_metrics_writer(desktop_container):
    app = create_embedded_app(desktop_container)

    assert app.state.container is desktop_container
    assert app.state.metrics is desktop_container.metrics_store()  # one metrics writer


def test_starting_the_embedded_api_never_upgrades_the_ledger_again(
    api, desktop_container, monkeypatch
):
    calls: list[str] = []
    monkeypatch.setattr(Container, "upgrade_ledger", lambda self: calls.append("upgrade"))
    monkeypatch.setattr(api_app, "start_runtime", lambda app: calls.append("start_runtime"))
    server = api()

    assert server.start() == "started" and server.wait_started()
    assert _get(server.port, "/api/admin/health").status_code == 200

    assert calls == []


def test_the_recovery_finding_of_the_desktop_reaches_the_health_route(api):
    server = api(recovery_pending=True)

    assert server.start() == "started" and server.wait_started()

    assert _get(server.port, "/api/admin/health").json()["recovery_pending"] is True


def test_the_api_signs_a_user_in_and_reads_the_ledger_the_desktop_opened(api, desktop_container):
    import secrets

    from loan_manager.application.interfaces.identity import Membership, Role

    provider = desktop_container.identity_provider()
    password = secrets.token_urlsafe(16)
    uid = provider.add_account("owner@finhive.local", password)
    desktop_container.memberships().add(Membership(uid, "org-1", "Test Org", Role.OWNER, True))
    token = provider.sign_in("owner@finhive.local", password).access_token
    server = api()
    assert server.start() == "started" and server.wait_started()

    me = httpx.get(
        f"http://127.0.0.1:{server.port}/api/me",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )

    assert me.status_code == 200 and me.json()["role"] == "owner"


# ---- loopback only ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "", "localhost", "::", "::1", "192.168.1.5", "127.0.0.2"],  # noqa: S104
)
def test_a_host_other_than_127_0_0_1_is_refused_when_the_object_is_built(host, desktop_container):
    with pytest.raises(ValueError, match="127.0.0.1 only"):
        EmbeddedApi(desktop_container, host=host)


def test_the_listening_socket_is_bound_to_127_0_0_1_and_nothing_else(api):
    server = api()

    assert server.start() == "started"

    assert server._socket.getsockname()[0] == "127.0.0.1"
    # and the real constants the launchers and the docs rely on have not moved
    assert api_app.LOCAL_HOST == "127.0.0.1" and api_app.LOCAL_PORT == 8765


def test_the_default_port_is_8765_on_loopback(desktop_container):
    assert EmbeddedApi(desktop_container).requested_port == 8765


# ---- the port is in use -----------------------------------------------------------------------


def test_a_port_in_use_is_reported_not_raised_and_logs_one_line_without_the_error_text(
    api, caplog
):
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        server = api(port=port)

        with caplog.at_level(logging.DEBUG):
            outcome = server.start()

    assert outcome == "port_in_use"
    lines = [r for r in caplog.records if r.name == lifecycle.logger.name]
    assert [r.getMessage() for r in lines] == [f"Web API not started: port {port} is in use"]
    assert "Address already in use" not in caplog.text and "Errno" not in caplog.text
    assert server.port is None


def test_the_status_bar_sentence_for_the_real_port_is_the_approved_one():
    assert port_in_use_message(8765) == "Web API not started: port 8765 is in use."


def test_the_desktop_starts_anyway_and_its_status_bar_says_the_port_is_in_use(
    qtbot, desktop_container, monkeypatch, caplog
):
    from PySide6.QtWidgets import QLabel, QMainWindow

    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        monkeypatch.setattr(api_app, "LOCAL_PORT", port)  # stands in for 8765
        window = QMainWindow()
        qtbot.addWidget(window)

        with caplog.at_level(logging.DEBUG):
            started = desktop.start_web_api(desktop_container, window)

    assert started is None  # nothing to stop, and the desktop carries on
    labels = [w.text() for w in window.statusBar().findChildren(QLabel)]
    assert f"Web API not started: port {port} is in use." in labels
    assert "Address already in use" not in caplog.text


def test_a_socket_failure_other_than_port_in_use_also_leaves_the_desktop_running(
    api, monkeypatch, caplog
):
    def refused(self, port):
        raise PermissionError(13, "Permission denied for Ravi Sharma on /Users/x/loans.db")

    monkeypatch.setattr(EmbeddedApi, "_bind", refused)
    server = api()

    with caplog.at_level(logging.DEBUG):
        assert server.start() == "failed"

    assert "Ravi" not in caplog.text and "/Users/" not in caplog.text
    assert "PermissionError" in caplog.text


# ---- stopping ---------------------------------------------------------------------------------


def test_stop_ends_the_server_thread_and_frees_the_port(api):
    server = api()
    assert server.start() == "started" and server.wait_started()
    port, thread = server.port, server._thread

    assert server.stop() is True

    assert not thread.is_alive()
    with socket.socket() as probe:  # the port can be bound again at once
        probe.bind(("127.0.0.1", port))


def test_stop_twice_and_stop_without_start_are_both_safe(api, desktop_container):
    server = api()
    assert server.start() == "started" and server.wait_started()

    assert server.stop() is True
    assert server.stop() is True
    assert EmbeddedApi(desktop_container).stop() is True


def test_stop_waits_at_most_the_stop_limit_for_a_server_that_will_not_exit(
    desktop_container, monkeypatch, caplog
):
    release = threading.Event()
    server = EmbeddedApi(desktop_container, port=0)
    fake = SimpleNamespace(should_exit=False, force_exit=False)
    thread = threading.Thread(target=lambda: release.wait(30), daemon=True)
    thread.start()
    server._server, server._thread = fake, thread
    monkeypatch.setattr(lifecycle, "STOP_WAIT_SECONDS", 0.3)

    started = time.monotonic()
    with caplog.at_level(logging.DEBUG):
        stopped = server.stop()
    waited = time.monotonic() - started
    release.set()
    thread.join(5)

    assert stopped is False and fake.should_exit is True and fake.force_exit is True
    assert 0.25 <= waited < 3
    assert "did not stop" in caplog.text


def test_the_stop_limit_is_five_seconds():
    assert lifecycle.STOP_WAIT_SECONDS == 5.0


def test_no_access_log_line_carries_a_query_string_with_a_name(api, caplog):
    server = api()
    assert server.start() == "started" and server.wait_started()

    with caplog.at_level(logging.DEBUG):
        _get(server.port, "/api/admin/health?borrower=ravikumar")

    # the server's own log lines only: the test's HTTP client logs its own request
    server_lines = [r.getMessage() for r in caplog.records if not r.name.startswith("http")]
    assert not [line for line in server_lines if "ravikumar" in line]


def test_uvicorn_does_not_take_over_the_apps_logging(api):
    before = {n: list(logging.getLogger(n).handlers) for n in ("", "uvicorn", "uvicorn.error")}
    server = api()

    assert server.start() == "started" and server.wait_started()

    after = {n: list(logging.getLogger(n).handlers) for n in ("", "uvicorn", "uvicorn.error")}
    assert after == before


# ---- main.py wiring ---------------------------------------------------------------------------


FULL_START = pytest.mark.skipif(
    sys.platform == "win32", reason="the full desktop start-up is run on Linux and macOS here"
)


class _Qt:
    """Lets `main.main()` build its QApplication in a process that already has one."""

    def __init__(self, qapp) -> None:
        self.qapp = qapp

    def __call__(self, argv):
        return self.qapp

    def __getattr__(self, name):  # `QApplication.instance()` and the rest, for pytest-qt
        return getattr(type(self.qapp), name)


@pytest.fixture
def run_main(qapp, monkeypatch):
    """Runs the real `main.main(argv)` up to the event loop, which is replaced by `during()`.
    Returns what happened, in order."""
    import PySide6.QtWidgets as widgets

    monkeypatch.setattr(widgets, "QApplication", _Qt(qapp))
    port = _free_port()
    monkeypatch.setattr(api_app, "LOCAL_PORT", port)  # stands in for 8765
    events: list = []
    real_stop = EmbeddedApi.stop
    real_shutdown = Container.shutdown

    def stop(self):
        events.append("api.stop")
        return real_stop(self)

    def shutdown(self):
        events.append("container.shutdown")
        return real_shutdown(self)

    monkeypatch.setattr(EmbeddedApi, "stop", stop)
    monkeypatch.setattr(Container, "shutdown", shutdown)

    def run(argv):
        def fake_loop(app):
            try:
                answer = _get(port, "/api/admin/health")
                events.append(("health", answer.status_code))
            except httpx.HTTPError as exc:
                events.append(("no api", type(exc).__name__))
            return 0

        monkeypatch.setattr(desktop, "_run_event_loop", fake_loop)
        with pytest.raises(SystemExit) as left:
            desktop.main(argv)
        return events, left.value.code, port

    return run


@FULL_START
def test_main_hosts_the_api_while_the_window_runs_and_stops_it_before_the_container(run_main):
    events, code, port = run_main([])

    assert code == 0
    assert events == [("health", 200), "api.stop", "container.shutdown"]  # shutdown ONCE, last
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))  # the port is free again


@FULL_START
def test_main_with_no_api_starts_no_server(run_main):
    events, code, _ = run_main(["--no-api"])

    assert code == 0
    assert events[0][0] == "no api"  # nothing listens
    assert events[1:] == ["container.shutdown"]  # and there was no API to stop


@FULL_START
def test_main_accepts_api_and_it_changes_nothing(run_main):
    events, code, _ = run_main(["--api"])

    assert code == 0 and events[0] == ("health", 200)


def test_parse_args_knows_no_api_and_ignores_the_launchers_other_words():
    assert desktop.parse_args([]).no_api is False
    assert desktop.parse_args(["--no-api"]).no_api is True
    assert desktop.parse_args(["demo", "--api", "--smoke"]).no_api is False
    assert desktop.parse_args(["--no-api", "demo-reset"]).no_api is True
    # an abbreviation of --no-api must not switch the API off by accident
    assert desktop.parse_args(["--no"]).no_api is False


# ---- #111: a start-up that waited too long for another process's upgrade -----------------------


def test_the_desktop_refuses_with_a_clear_message_when_another_process_holds_the_upgrade(
    monkeypatch, capsys
):
    from loan_manager.infrastructure.alembic_migrations import LedgerUpgradeBusyError

    def busy(self):
        raise LedgerUpgradeBusyError

    monkeypatch.setattr(Container, "upgrade_ledger", busy)
    monkeypatch.setattr(desktop, "_run_event_loop", lambda app: pytest.fail("must not start"))

    with pytest.raises(SystemExit) as left:
        desktop.main(["--no-api"])

    assert left.value.code == 1
    err = capsys.readouterr().err
    assert "Another Loan Manager window is still bringing the database up to date" in err
    assert "wait a minute, then start Loan Manager again" in err
    assert "LedgerUpgradeBusyError" not in err  # said in words, not as an error type


def test_the_api_names_the_busy_upgrade_as_its_refusal(monkeypatch):
    from loan_manager.api.lifecycle import StartupError
    from loan_manager.infrastructure.alembic_migrations import LedgerUpgradeBusyError

    def busy(self):
        raise LedgerUpgradeBusyError

    monkeypatch.setattr(Container, "upgrade_ledger", busy)
    from fastapi.testclient import TestClient
    from loan_manager.api.app import create_app

    with pytest.raises(StartupError) as refused, TestClient(create_app()):
        pass  # pragma: no cover

    assert str(refused.value) == (
        "another Loan Manager is still upgrading the ledger: start again soon"
    )
