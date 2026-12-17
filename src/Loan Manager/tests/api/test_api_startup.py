"""Wave 2, lane P (KCH-102): the API starts as a service (scope items 1 and 2).

`uvicorn loan_manager.api.app:app` must start against a throwaway ledger and answer
/api/admin/health; a failed ledger upgrade must stop start-up so that nothing serves.
The server is the real uvicorn on a free loopback port, run in a thread of this process
(conftest has already pointed every data path at tmp_path).
"""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import loan_manager.api.lifecycle as lifecycle
import pytest
import uvicorn
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app
from loan_manager.api.lifecycle import StartupError
from loan_manager.api.metrics import is_endpoint_event
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import SqlAlchemyMetricsStore
from loan_manager.infrastructure.security.key_provider import KeyConfigurationError
from sqlalchemy import inspect

from tests.postgres_support import assert_throwaway

SRC_DIR = Path(__file__).resolve().parents[2]
TARGET = "loan_manager.api.app:app"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _listening(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
    except OSError:
        return False
    return True


class _Running:
    """The real uvicorn server, started the way the launchers start it."""

    def __init__(self, target=TARGET) -> None:
        self.port = _free_port()
        self.server = uvicorn.Server(
            uvicorn.Config(
                target, host="127.0.0.1", port=self.port, log_level="warning", access_log=False
            )
        )
        self.exit_code: int | str | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            self.server.run()
        except SystemExit as exit_:  # uvicorn exits 3 (STARTUP_FAILURE) when the lifespan fails
            self.exit_code = exit_.code

    def start(self) -> None:
        self.thread.start()

    def wait_started(self, seconds: float = 20) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and self.thread.is_alive():
            if self.server.started:
                return True
            time.sleep(0.05)
        return self.server.started

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=20)
        assert not self.thread.is_alive(), "the server did not stop"


@pytest.fixture
def server():
    running = _Running()
    yield running
    if running.thread.is_alive():
        running.stop()


# ---- importing the module is free ------------------------------------------------------------


def test_importing_the_app_module_opens_no_ledger_reads_no_key_and_touches_no_disk(tmp_path):
    data = tmp_path / "fresh-data"
    code = (
        "import loan_manager.api.app as a\n"
        "from loan_manager.infrastructure.database.session import DatabaseSession\n"
        "from loan_manager.infrastructure.security import key_provider\n"
        "assert a.app is not None\n"
        "assert DatabaseSession._engine is None, 'the ledger was opened at import'\n"
        "assert a.app.state.container is None, 'a Container was built at import'\n"
        "print('IMPORT-OK')\n"
    )
    env = {**os.environ, "FINHIVE_DATA_DIR": str(data), "PYTHONPATH": str(SRC_DIR)}
    env.pop("FINHIVE_DB_PATH", None)
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "IMPORT-OK" in done.stdout, done.stdout + done.stderr
    assert not data.exists(), f"import created {sorted(p.name for p in data.rglob('*'))}"


def test_app_is_a_module_level_object_the_documented_uvicorn_target_can_import():
    import loan_manager.api.app as module
    from uvicorn.importer import import_from_string

    assert hasattr(module, "app"), "loan_manager.api.app has no `app` for uvicorn to serve"
    assert import_from_string(TARGET) is module.app
    assert module.app.title == "FinHive Loan Manager API"
    assert module.app.state.container is None


# ---- the real server -------------------------------------------------------------------------


def test_uvicorn_starts_the_app_on_a_loopback_port_and_health_answers(
    server, tmp_path, monkeypatch
):
    seen: dict = {}
    real_upgrade = Container.upgrade_ledger

    def spy(self):
        seen["started_when_upgrade_ran"] = server.server.started
        seen["upgrades"] = seen.get("upgrades", 0) + 1
        real_upgrade(self)

    monkeypatch.setattr(Container, "upgrade_ledger", spy)
    server.start()
    assert server.wait_started(), "the server did not start"

    response = httpx.get(f"http://127.0.0.1:{server.port}/api/admin/health", timeout=10)
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("cache-control") == "no-store"

    # the ledger upgrade ran once, BEFORE the server accepted a connection
    assert seen == {"started_when_upgrade_ran": False, "upgrades": 1}
    # ... on the tmp_path ledger, and it is at the latest revision
    engine = DatabaseSession.get_engine()
    if engine.dialect.name == "sqlite":
        assert config.DB_PATH.is_relative_to(tmp_path) and config.DB_PATH.exists()
    else:  # a Postgres run (lane PG): the throwaway database, never a real ledger
        assert assert_throwaway(engine.url.database)
    assert "metrics_events" in inspect(DatabaseSession.get_engine()).get_table_names()
    # an unknown path is a problem body even through the real stack
    nope = httpx.get(f"http://127.0.0.1:{server.port}/api/nope", timeout=10)
    assert nope.status_code == 404 and nope.headers["content-type"] == "application/problem+json"
    server.stop()
    assert not _listening(server.port)


def test_the_request_metrics_reach_the_ledger_of_the_running_server(server):
    server.start()
    assert server.wait_started()
    for _ in range(3):
        httpx.get(f"http://127.0.0.1:{server.port}/api/admin/health", timeout=10)
    httpx.get(f"http://127.0.0.1:{server.port}/api/secret-name/100000", timeout=10)
    server.stop()  # the lifespan flushes the writer on the way out
    DatabaseSession.initialize(config.DB_PATH)
    events = SqlAlchemyMetricsStore(DatabaseSession.get_session).events_since(datetime(2000, 1, 1))
    counted = {}
    for event in events:
        if is_endpoint_event(event):  # start-up also timed the status recompute, a use case
            counted[event.name] = counted.get(event.name, 0) + 1
    assert counted == {"GET /api/admin/health": 3, "<unmatched>": 1}


def test_a_failed_ledger_upgrade_stops_start_up_and_nothing_serves(server, monkeypatch, caplog):
    def fail(self):
        raise RuntimeError("database is locked for Ravi Sharma 100000")

    monkeypatch.setattr(Container, "upgrade_ledger", fail)
    server.start()
    answered = False
    deadline = time.monotonic() + 15
    while server.thread.is_alive() and time.monotonic() < deadline:
        answered = answered or _listening(server.port)
        time.sleep(0.02)
    assert server.server.started is False, "the server started although the upgrade failed"
    assert answered is False, "something answered while start-up was failing"
    assert not server.thread.is_alive(), "uvicorn kept running after a failed start-up"
    assert server.exit_code == 3  # uvicorn's STARTUP_FAILURE
    assert not _listening(server.port)
    # the failure is reported by type, and the lifespan state is clean for the next start
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in text
    assert "Ravi" not in text and "100000" not in text


def test_a_stream_that_breaks_after_it_started_prints_no_exception_text_to_the_console(capfd):
    from fastapi import APIRouter
    from fastapi.responses import StreamingResponse

    router = APIRouter(prefix="/api/_probe")

    @router.get("/stream")
    def stream() -> StreamingResponse:
        def chunks():
            yield b"first chunk"
            raise RuntimeError("stream broke for Ravi Sharma 100000")

        return StreamingResponse(chunks())

    running = _Running(create_app(SimpleNamespace(), extra_routers=(router,)))
    running.start()
    assert running.wait_started()
    with contextlib.suppress(httpx.HTTPError):  # the client sees a cut-off response, as it should
        httpx.get(f"http://127.0.0.1:{running.port}/api/_probe/stream", timeout=10)
    running.stop()
    shown = "".join(capfd.readouterr())
    assert "Ravi" not in shown and "100000" not in shown and "stream broke" not in shown
    assert "Traceback" not in shown


# ---- the lifespan, without a socket ----------------------------------------------------------


def _start(app):
    with TestClient(app):
        pass


def test_the_lifespan_builds_the_container_upgrades_first_and_clears_it_on_exit():
    import loan_manager.api.app as module

    order: list[str] = []
    real_upgrade = Container.upgrade_ledger

    def upgrade(self):
        order.append("upgrade")
        real_upgrade(self)

    Container.upgrade_ledger = upgrade  # restored below
    try:
        with TestClient(module.app) as client:
            order.append("serving")
            assert module.app.state.container is not None
            assert client.get("/api/admin/health").status_code == 200
    finally:
        Container.upgrade_ledger = real_upgrade
    assert order == ["upgrade", "serving"]
    assert module.app.state.container is None  # a second start builds a fresh one


def _writer_threads() -> int:
    return sum(t.name == "metrics-writer" and t.is_alive() for t in threading.enumerate())


def test_the_lifespan_leaves_no_use_case_timing_and_no_writer_thread_behind():
    import loan_manager.api.app as module
    from loan_manager.application import health_metrics

    health_metrics.uninstall_use_case_timing()  # start from a clean process
    threads_before = _writer_threads()
    with TestClient(module.app):
        assert health_metrics._ORIGINALS, "the lifespan should have timed the use cases"
        assert _writer_threads() == threads_before + 1
    assert health_metrics._ORIGINALS == {}, "use-case timing is still installed after shutdown"
    assert health_metrics._sink is None
    assert _writer_threads() == threads_before, "a metrics writer thread outlived the lifespan"


def test_a_closed_metrics_store_writes_what_is_queued_then_drops_the_rest():
    from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
        SqlAlchemyMetricsStore,
    )

    DatabaseSession.initialize(config.DB_PATH)
    Container().upgrade_ledger()
    store = SqlAlchemyMetricsStore(DatabaseSession.get_session, background=True)
    store.record_use_case("Before", 1, "ok")
    store.close()
    store.close()  # twice is fine
    store.record_use_case("After", 1, "ok")
    assert not store._writer.is_alive()
    names = [e.name for e in store.events_since(datetime(2000, 1, 1))]
    assert names == ["Before"] and store.dropped_count == 1


def test_start_up_runs_the_desktop_steps_in_the_desktop_order(monkeypatch):
    import loan_manager.main as desktop

    order: list[str] = []

    def spy(owner, name, label):
        real = getattr(owner, name)

        def wrapper(*args, **kwargs):
            order.append(label)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    spy(desktop, "check_recovery_file", "recovery file")
    spy(Container, "get_key_ring", "key ring")
    spy(Container, "upgrade_ledger", "ledger upgrade")
    spy(desktop, "recompute_statuses", "status recompute")
    # Lane W-ACCT (Q147): the key rotation check comes right after the upgrade, as in main.py.
    # Stubbed: the real one reads the (cached) key ring again, which this order does not count.
    monkeypatch.setattr(
        Container, "rotate_key_at_start", lambda self: order.append("key rotation check")
    )
    with TestClient(create_app()):
        pass
    assert order == [
        "recovery file", "key ring", "ledger upgrade", "key rotation check", "status recompute",
    ]


def test_a_waiting_recovery_file_is_reported_by_health_like_the_desktop_warns():
    config.RECOVERY_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.RECOVERY_FILE.write_text("{}", encoding="utf-8")
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/api/admin/health").json()["recovery_pending"] is True
    config.RECOVERY_FILE.unlink()
    with TestClient(create_app()) as client:
        assert client.get("/api/admin/health").json()["recovery_pending"] is False


def test_a_recovery_check_that_fails_stops_start_up_before_the_ledger_is_opened(monkeypatch):
    def broken(self):
        raise PermissionError("cannot stat /Users/x/approval_recovery.tmp for Ravi")

    monkeypatch.setattr(
        "loan_manager.infrastructure.recovery.recovery_service.RecoveryService.exists", broken
    )
    opened = []
    monkeypatch.setattr(Container, "get_key_ring", lambda self, also_protect=(): opened.append(1))
    with pytest.raises(StartupError) as caught:
        _start(create_app())
    assert str(caught.value) == "the approval recovery file could not be checked (PermissionError)"
    assert opened == []


def test_a_status_recompute_that_fails_stops_start_up(monkeypatch):
    def broken(container):
        raise RuntimeError("bad row for Ravi Sharma 100000")

    monkeypatch.setattr("loan_manager.main.recompute_statuses", broken)
    with pytest.raises(StartupError) as caught:
        _start(create_app())
    assert str(caught.value) == "the loan statuses could not be recomputed (RuntimeError)"
    assert "Ravi" not in str(caught.value)


def test_a_container_handed_to_create_app_is_used_as_it_is(monkeypatch):
    def refuse(app):
        raise AssertionError("the lifespan built its own Container")

    monkeypatch.setattr("loan_manager.api.app.start_runtime", refuse)
    container = SimpleNamespace()
    app = create_app(container)
    with TestClient(app) as client:
        assert app.state.container is container
        assert client.get("/api/admin/health").status_code == 200
    assert app.state.container is container


def test_an_unusable_key_stops_start_up_and_names_only_the_error_type(monkeypatch):
    def bad_key(self, also_protect=()):
        raise KeyConfigurationError("the key file /Users/x/master_key.key is corrupt")

    monkeypatch.setattr(Container, "get_key_ring", bad_key)
    with pytest.raises(StartupError) as caught:
        _start(create_app())
    assert str(caught.value) == "the encryption key is not usable (KeyConfigurationError)"
    assert caught.value.__suppress_context__ is True


def test_a_failed_upgrade_raises_a_startup_error_with_the_type_name_only(monkeypatch):
    monkeypatch.setattr(
        Container, "upgrade_ledger", lambda self: (_ for _ in ()).throw(OSError("disk full: Ravi"))
    )
    with pytest.raises(StartupError) as caught:
        _start(create_app())
    assert str(caught.value) == "the ledger could not be upgraded (OSError)"
    assert "Ravi" not in str(caught.value) and caught.value.__suppress_context__ is True


def test_a_ledger_that_predates_encryption_is_refused_not_migrated(monkeypatch):
    monkeypatch.setattr(
        "loan_manager.infrastructure.migrations.encrypt_existing_rows.needs_migration",
        lambda path: True,
    )
    migrated = []
    monkeypatch.setattr(Container, "upgrade_ledger", lambda self: migrated.append(1))
    with pytest.raises(StartupError, match="predates encryption"):
        _start(create_app())
    assert migrated == []


def test_a_ledger_that_predates_report_proposals_is_refused_not_migrated(monkeypatch):
    monkeypatch.setattr(
        "loan_manager.infrastructure.migrations.add_report_proposal_columns.needs_migration",
        lambda path: True,
    )
    migrated = []
    monkeypatch.setattr(Container, "upgrade_ledger", lambda self: migrated.append(1))
    with pytest.raises(StartupError, match="predates report proposals"):
        _start(create_app())
    assert migrated == []


def test_the_module_names_one_lifecycle_entry_point():
    assert callable(lifecycle.start_runtime) and callable(lifecycle.stop_runtime)
