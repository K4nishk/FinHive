"""Wave 4, lane SYNC (decisions Q124 option a, Q125): the web app as its own service.

`loan_manager.web_service` serves the desktop's own app (`create_embedded_app`) with no desktop
window. These tests use the real uvicorn and the real Container on a throwaway ledger (conftest
points every data path at tmp_path), on a free loopback port. The Windows-only parts (the console
close handler, bringing the window back) are run here against fake `kernel32`/`user32` objects
(rule 19); the real Windows calls are not run on this machine.
"""

from __future__ import annotations

import re
import socket
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import loan_manager.web_service as web_service
import pytest
from loan_manager import config
from loan_manager.api.app import create_embedded_app
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.container import Container
from loan_manager.domain.entities.report import Report
from loan_manager.domain.value_objects.report_id import ReportId
from loan_manager.domain.value_objects.status import CalculationMode, ReportActor, ReportStatus
from loan_manager.embedded_api import EmbeddedApi, bind_loopback, port_in_use_message
from loan_manager.infrastructure.database.models import ReportModel
from loan_manager.infrastructure.database.session import DatabaseSession

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


@pytest.fixture
def container():
    """A Container as the service has it after its start-up: ledger open, upgraded, metrics on."""
    DatabaseSession.initialize(config.DB_PATH)
    built = Container()
    built.get_key_ring()
    built.upgrade_ledger()
    built.start_metrics()
    yield built
    built.shutdown()


class Running:
    """A `WebService` run in a background thread, as a test needs it (the real one runs in the
    main thread). Stopped and joined at the end of the test."""

    def __init__(self, container, **kwargs) -> None:
        self.ready = threading.Event()
        self.service = web_service.WebService(
            container, bind_loopback(0), on_started=self.ready.set, **kwargs
        )
        self.thread = threading.Thread(target=self.service.run, name="test-web-service")
        self.thread.start()
        assert self.ready.wait(15), "the service never started"

    @property
    def port(self) -> int:
        return self.service.port

    def get(self, path: str) -> httpx.Response:
        return httpx.get(f"http://127.0.0.1:{self.port}{path}", timeout=10)

    def stop(self) -> None:
        self.service.stop()
        self.thread.join(15)


@pytest.fixture
def running(container):
    started: list[Running] = []

    def start(**kwargs) -> Running:
        started.append(Running(container, **kwargs))
        return started[-1]

    yield start
    for run in started:
        run.stop()


def _route_table(app) -> dict[str, list[str]]:
    """Every served path and its methods. FastAPI nests included routers, so the table is read
    from the schema it builds (built even when the app serves no `/api/openapi.json`)."""
    paths = app.openapi()["paths"]
    table = {path: sorted(item) for path, item in paths.items()}
    assert len(table) > 20  # the service routers are in it, not just health and /api/me
    return table


def _report(container, rid: str, expires: datetime) -> None:
    when = datetime(2026, 5, 1)
    with container.get_uow() as uow:
        uow.reports.save(
            Report(
                id=None,
                report_id=ReportId(rid),
                report_mode=CalculationMode.MONTHLY,
                status=ReportStatus.APPROVED,
                records=[],
                created_at=when,
                updated_at=when,
                actor=ReportActor.FORM,
            )
        )
        uow.commit()
    with container.get_uow() as uow:
        uow.session.query(ReportModel).filter(ReportModel.report_id == rid).update(
            {"expires_at": expires.astimezone(UTC).replace(tzinfo=None)},
            synchronize_session=False,
        )
        uow.commit()


def _report_ids(container) -> set[str]:
    with container.get_uow() as uow:
        return {row[0] for row in uow.session.query(ReportModel.report_id).all()}


# ---- the same app as the desktop's ------------------------------------------------------------


def test_the_service_serves_the_same_routes_and_guards_as_the_desktops_embedded_app(container):
    with bind_loopback(0) as sock:
        service = web_service.WebService(container, sock)
        desktop = create_embedded_app(container, port=sock.getsockname()[1])

    assert _route_table(service.app) == _route_table(desktop)
    assert [m.cls for m in service.app.user_middleware] == [m.cls for m in desktop.user_middleware]
    assert (service.app.openapi_url, service.app.docs_url) == (None, None)  # docs off (4b-1 S2)
    assert service.app.state.purge_every == desktop.state.purge_every == 3600


def test_the_service_answers_with_the_desktops_host_guard_headers_and_no_docs(running):
    run = running()

    health = run.get("/api/admin/health")
    assert health.status_code == 200 and health.json()["status"] == "ok"
    assert health.headers["x-content-type-options"] == "nosniff"
    assert run.get("/api/openapi.json").status_code == 404
    rebound = httpx.get(
        f"http://127.0.0.1:{run.port}/api/admin/health",
        headers={"Host": "attacker.example"},
        timeout=10,
    )
    assert rebound.status_code == 400


def test_uvicorn_ignores_proxy_headers_and_caps_the_graceful_stop(container):
    with bind_loopback(0) as sock:
        service = web_service.WebService(container, sock)

    assert service._server.config.proxy_headers is False
    assert service._server.config.access_log is False
    assert service._server.config.timeout_graceful_shutdown == web_service.GRACEFUL_SECONDS
    assert web_service.GRACEFUL_SECONDS < web_service.CLOSE_WAIT_SECONDS < 5  # Windows' 5 s


def test_the_service_uses_the_desktops_port_unless_a_self_check_runs(monkeypatch, tmp_path):
    monkeypatch.delenv("FINHIVE_SELFCHECK", raising=False)
    assert web_service.requested_port() == 8765 == web_service.PORT
    monkeypatch.setenv("FINHIVE_SELFCHECK", "1")
    monkeypatch.setenv("FINHIVE_DATA_DIR", str(tmp_path))
    assert web_service.requested_port() == 0  # the launcher self-check: a throwaway folder


def test_the_service_binds_127_0_0_1_and_refuses_any_other_host():
    with bind_loopback(0) as sock:
        assert sock.getsockname()[0] == "127.0.0.1"
    with pytest.raises(ValueError):
        bind_loopback(0, "0.0.0.0")  # noqa: S104 - the refusal is the point


# ---- the purge at start ------------------------------------------------------------------------


def test_the_service_purges_expired_reports_before_it_serves_on_the_injected_clock(
    container, running
):
    # Expired only on the injected clock: on the real clock both still have years to run.
    _report(container, "RPT_20260501_901", NOW - timedelta(minutes=1))
    _report(container, "RPT_20260501_902", NOW + timedelta(days=1))
    container.clock = FixedClock(NOW.date(), now=NOW)

    running()  # returns once the server answers: the lifespan has purged by then

    assert _report_ids(container) == {"RPT_20260501_902"}


# ---- shutdown -----------------------------------------------------------------------------------


def test_stop_ends_run_frees_the_port_and_leaves_no_thread_of_the_service(container):
    before = set(threading.enumerate())
    run = Running(container)
    port = run.port

    run.stop()

    assert not run.thread.is_alive()
    leftover = [t for t in threading.enumerate() if t not in before and t.is_alive()]
    for thread in leftover:
        thread.join(2)  # an asyncio worker on its way out
    assert [t.name for t in leftover if t.is_alive()] == []
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))  # free again


def test_main_shuts_the_container_down_once_after_the_server(monkeypatch, container):
    order: list[str] = []
    real_run = web_service.WebService.run

    def run_then_stop(self):
        threading.Timer(0.2, self.stop).start()
        real_run(self)
        order.append("server stopped")

    monkeypatch.setattr(web_service.WebService, "run", run_then_stop)
    monkeypatch.setattr(web_service, "start_up", lambda: (container, False))
    real_shutdown = container.shutdown

    def shutdown():
        order.append("container.shutdown")
        real_shutdown()

    monkeypatch.setattr(container, "shutdown", shutdown)

    assert web_service.main([], port=0, open_url=lambda url: None) == 0
    assert order == ["server stopped", "container.shutdown"]


def test_a_purge_still_writing_at_stop_ends_before_the_container_shuts_down(
    monkeypatch, container
):
    """Lane DEL's S2 on the service's own path: the service stops while an hourly purge holds
    its transaction. `Container.shutdown` disposes the engine, so it must come after that purge
    ends. The stand-in shutdown releases the purge, so a service that shuts down too early
    records it first; one that waits lets the purge run out its 1 s hold."""
    import loan_manager.api.app as app_module

    order: list[str] = []
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def purge(_container) -> int:
        calls.append(1)
        if len(calls) == 2:  # the first timer purge; the first call is the start-up purge
            order.append("purge-start")
            started.set()
            release.wait(1.0)
            order.append("purge-end")
        return 0

    real_embedded = app_module.create_embedded_app

    def embedded_with_a_fast_timer(*args, **kwargs):
        app = real_embedded(*args, **kwargs)
        app.state.purge_every = 0.01  # the hour, shortened so the timer purge runs at once
        return app

    real_run = web_service.WebService.run

    def run_then_stop_mid_purge(self):
        def stop_once_the_purge_writes() -> None:
            if started.wait(10):
                self.stop()

        threading.Thread(target=stop_once_the_purge_writes, name="test-stopper").start()
        real_run(self)

    real_shutdown = container.shutdown

    def shutdown():
        order.append("container.shutdown")
        release.set()
        real_shutdown()

    monkeypatch.setattr(app_module, "purge_expired", purge)
    monkeypatch.setattr(app_module, "create_embedded_app", embedded_with_a_fast_timer)
    monkeypatch.setattr(web_service.WebService, "run", run_then_stop_mid_purge)
    monkeypatch.setattr(web_service, "start_up", lambda: (container, False))
    monkeypatch.setattr(container, "shutdown", shutdown)

    assert web_service.main([], port=0, open_url=lambda url: None) == 0
    assert order == ["purge-start", "purge-end", "container.shutdown"]


# ---- opening the browser -----------------------------------------------------------------------


def test_open_browser_opens_the_address_once_the_server_answers(monkeypatch, container):
    opened: list[tuple[str, int]] = []

    def open_url(url: str) -> None:
        try:
            status = httpx.get(f"{url}api/admin/health", timeout=10).status_code
        except httpx.TransportError:  # nothing answers yet
            status = None
        opened.append((url, status))
        threading.Timer(0.1, stop.set).start()

    stop = threading.Event()
    real_run = web_service.WebService.run

    def run_until_opened(self):
        threading.Thread(target=lambda: (stop.wait(15), self.stop()), daemon=True).start()
        real_run(self)

    monkeypatch.setattr(web_service.WebService, "run", run_until_opened)
    monkeypatch.setattr(web_service, "start_up", lambda: (container, False))

    assert web_service.main(["--open-browser"], port=0, open_url=open_url) == 0
    assert len(opened) == 1
    url, status = opened[0]
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/", url) and status == 200


def test_without_open_browser_nothing_is_opened(monkeypatch, container):
    opened: list[str] = []
    real_run = web_service.WebService.run

    def run_briefly(self):
        threading.Timer(0.3, self.stop).start()
        real_run(self)

    monkeypatch.setattr(web_service.WebService, "run", run_briefly)
    monkeypatch.setattr(web_service, "start_up", lambda: (container, False))

    assert web_service.main([], port=0, open_url=opened.append) == 0
    assert opened == []


# ---- the port is taken -------------------------------------------------------------------------


@pytest.fixture
def quick_health_probe(monkeypatch):
    """Review N5: a port whose program never answers cost the full 2 s health wait in three tests
    (6 s on every run). The real probe is unchanged; its wait is a module constant."""
    monkeypatch.setattr(web_service, "HEALTH_TIMEOUT_SECONDS", 0.2, raising=False)


def test_the_health_probe_gives_up_after_its_configured_wait_on_a_silent_port(
    quick_health_probe,
):
    import time

    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(1)  # accepts the connection (the kernel does), never answers
        began = time.monotonic()
        answered = web_service.finhive_answers(silent.getsockname()[1])
        waited = time.monotonic() - began

    assert answered is False
    assert waited < 1.0




def test_a_port_held_by_another_program_is_refused_with_the_desktops_sentence(
    monkeypatch, capsys, quick_health_probe
):
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]

        code = web_service.main(["--open-browser"], port=port, open_url=pytest.fail)

    assert code == 1
    assert port_in_use_message(port) in capsys.readouterr().err


def test_a_port_held_by_a_running_finhive_opens_that_one_and_starts_nothing(
    monkeypatch, container, capsys
):
    monkeypatch.delenv("FINHIVE_DB_PATH", raising=False)  # no particular ledger was asked for
    desktop = EmbeddedApi(container, port=0)  # the desktop's own API, already serving
    assert desktop.start() == "started" and desktop.wait_started()
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    opened: list[str] = []
    port = desktop.port
    try:
        code = web_service.main(["--open-browser"], port=port, open_url=opened.append)
    finally:
        desktop.stop()

    assert code == 0
    assert opened == [f"http://127.0.0.1:{port}/"]
    assert web_service.already_open_message(port) in capsys.readouterr().out


def test_a_running_finhive_is_not_opened_for_a_chosen_ledger_it_may_not_be_serving(
    monkeypatch, container, capsys
):
    """Review N6: `web demo` sets FINHIVE_DB_PATH. A FinHive already on the port may be the
    desktop on the real ledger, so its address is not opened as if it were the demo."""
    monkeypatch.setenv("FINHIVE_DB_PATH", str(Path(config.DB_PATH).with_name("demo.db")))
    desktop = EmbeddedApi(container, port=0)
    assert desktop.start() == "started" and desktop.wait_started()
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    port = desktop.port
    try:
        code = web_service.main(["--open-browser"], port=port, open_url=pytest.fail)
    finally:
        desktop.stop()

    assert code == 1
    err = capsys.readouterr().err
    assert f"FinHive is already open on port {port}" in err
    assert "another ledger" in err
    assert "Close it, then start FinHive Web again." in err


def test_keep_window_brings_the_window_back_and_waits_for_enter_on_a_refusal(
    monkeypatch, quick_health_probe
):
    shown: list[bool] = []
    asked: list[str] = []
    monkeypatch.setattr(web_service, "show_window", lambda: shown.append(True) or True)
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        code = web_service.main(
            ["--keep-window"], port=holder.getsockname()[1], wait=asked.append
        )

    assert (code, shown, asked) == (1, [True], ["Press Enter to close this window."])


def test_a_refusal_without_keep_window_does_not_wait(monkeypatch, quick_health_probe):
    monkeypatch.setattr(web_service, "show_window", lambda: pytest.fail("window shown"))
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        assert web_service.main([], port=holder.getsockname()[1], wait=pytest.fail) == 1


def test_a_refused_start_up_names_the_step_frees_the_port_and_exits_1(monkeypatch, capsys):
    from loan_manager.api.lifecycle import StartupError

    def refuse():
        raise StartupError("the encryption key is not usable (KeyConfigurationError)")

    monkeypatch.setattr(web_service, "start_up", refuse)
    with bind_loopback(0) as probe:
        port = probe.getsockname()[1]

    assert web_service.main([], port=port, wait=pytest.fail) == 1
    err = capsys.readouterr().err
    assert "FinHive Web could not start: the encryption key is not usable" in err
    with socket.socket() as probe:  # nothing listens there any more
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_any_start_up_error_keeps_the_window_open_with_a_message_naming_only_the_type(
    monkeypatch, capsys
):
    """Review S1: a plain `OperationalError` (a locked or read-only ledger) used to be re-raised,
    and the minimised window closed with the traceback. Now it is shown and waited on."""
    import sqlite3

    shown: list[bool] = []
    asked: list[str] = []

    def locked():
        raise sqlite3.OperationalError("database is locked: SECRET-LEDGER-DETAIL")

    monkeypatch.setattr(web_service, "start_up", locked)
    monkeypatch.setattr(web_service, "show_window", lambda: shown.append(True) or True)
    with bind_loopback(0) as probe:
        port = probe.getsockname()[1]

    code = web_service.main(["--keep-window"], port=port, wait=asked.append)

    assert (code, shown, asked) == (1, [True], ["Press Enter to close this window."])
    err = capsys.readouterr().err
    assert "FinHive Web could not start (OperationalError)." in err
    assert web_service.LOG_NAME in err
    assert "SECRET-LEDGER-DETAIL" not in err
    with socket.socket() as probe:  # the port is freed
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_start_up_is_the_apis_headless_start_and_reports_the_recovery_file(monkeypatch):
    seen = []

    def fake_start(app):
        seen.append(app)
        app.state.recovery_pending = True
        return "the container"

    import loan_manager.api.lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "start_runtime", fake_start)
    assert web_service.start_up() == ("the container", True)
    assert len(seen) == 1


# ---- Windows: closing the window (faked kernel32, rule 19) --------------------------------------


class FakeKernel32:
    def __init__(self, registered: bool = True, window: int = 77) -> None:
        self.handlers: list = []
        self._registered = registered
        self._window = window

    def SetConsoleCtrlHandler(self, handler, add):  # noqa: N802 - the Windows name
        self.handlers.append((handler, add))
        return 1 if self._registered else 0

    def GetConsoleWindow(self):  # noqa: N802 - the Windows name
        return self._window


def _install(stop, finished, kernel32):
    return web_service.install_close_handler(
        stop, finished, platform="win32", kernel32=kernel32, make_callback=lambda fn: fn
    )


@pytest.mark.parametrize(
    "event",
    [web_service.CTRL_CLOSE_EVENT, web_service.CTRL_LOGOFF_EVENT, web_service.CTRL_SHUTDOWN_EVENT],
)
def test_closing_the_window_stops_the_server_and_waits_for_the_shutdown_to_finish(event):
    kernel32 = FakeKernel32()
    finished = threading.Event()
    calls: list[str] = []

    def stop():
        calls.append("stop")
        threading.Timer(0.2, lambda: (calls.append("finished"), finished.set())).start()

    handler = _install(stop, finished, kernel32)
    assert kernel32.handlers == [(handler, 1)]

    answer = handler(event)  # Windows runs it on its own thread, and ends the process after it

    assert answer == 1 and calls == ["stop", "finished"]
    assert finished.is_set()


def test_the_close_handler_gives_up_waiting_before_windows_ends_the_process(monkeypatch):
    import time

    monkeypatch.setattr(web_service, "CLOSE_WAIT_SECONDS", 0.05)
    handler = _install(lambda: None, threading.Event(), FakeKernel32())
    began = time.monotonic()
    assert handler(web_service.CTRL_CLOSE_EVENT) == 1  # returns although nothing finished
    assert time.monotonic() - began < 1.0


@pytest.mark.parametrize("event", [0, 1])  # CTRL_C_EVENT, CTRL_BREAK_EVENT
def test_ctrl_c_and_ctrl_break_are_left_to_uvicorn(event):
    stops: list[str] = []
    handler = _install(lambda: stops.append("stop"), threading.Event(), FakeKernel32())
    assert handler(event) == 0 and stops == []


def test_a_failed_registration_is_logged_and_returns_none(caplog):
    assert _install(lambda: None, threading.Event(), FakeKernel32(registered=False)) is None
    assert "window-close handler was not installed" in caplog.text


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_no_close_handler_outside_windows(platform):
    kernel32 = FakeKernel32()
    assert (
        web_service.install_close_handler(
            lambda: None,
            threading.Event(),
            platform=platform,
            kernel32=kernel32,
            make_callback=lambda fn: fn,
        )
        is None
    )
    assert kernel32.handlers == []


def test_show_window_restores_the_console_window_on_windows_only():
    shown: list[tuple] = []

    class User32:
        def ShowWindow(self, window, how):  # noqa: N802 - the Windows name
            shown.append((window, how))

    assert web_service.show_window(platform="win32", kernel32=FakeKernel32(), user32=User32())
    assert shown == [(77, 9)]  # SW_RESTORE: shown again at its old size, not minimised
    assert not web_service.show_window(
        platform="win32", kernel32=FakeKernel32(window=0), user32=User32()
    )
    assert not web_service.show_window(platform="darwin", kernel32=None, user32=None)
    assert shown == [(77, 9)]


# ---- what the module may do --------------------------------------------------------------------


def test_the_service_logs_to_its_own_file_not_the_desktops(monkeypatch, tmp_path):
    import logging

    root = logging.getLogger()
    saved = root.handlers[:]
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    root.handlers = []
    try:
        web_service.setup_service_logging()
        files = [h.baseFilename for h in root.handlers if hasattr(h, "baseFilename")]
        window = [h for h in root.handlers if not hasattr(h, "baseFilename")]
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers = saved

    assert files == [str(tmp_path / "logs" / "web-service.log")]
    assert [h.level for h in window] == [logging.WARNING]


def test_the_service_connects_only_to_its_own_loopback_health_route():
    """Like `embedded_api.py` (review N8): it listens; the one connection it makes is the check
    that the program already on the port is a FinHive."""
    source = Path(web_service.__file__).read_text(encoding="utf-8")
    assert not re.search(r"\.connect(_ex)?\(|create_connection|import (httpx|requests)", source)
    assert source.count("urlopen(") == 1
    assert re.findall(r'f"(http://[^"{]*)', source) == ["http://127.0.0.1:"] * 2
