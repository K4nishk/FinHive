"""Lane W-ACCT, decision Q160: the desktop and the web service each hold a slot for their life, and
whichever starts second quits without touching the ledger.

In-process tests of the two start paths (`web_service.main`, `main.main`). Another process's slot
is a second `claim()` on the same data folder (conftest points `DATA_DIR` at tmp_path): an OS
file lock taken through one open file is refused through another. The real two-process orders
(desktop then service, service then desktop, two of each, a crashed holder) are in
`tests/integration/test_single_instance_processes.py`.
"""

from __future__ import annotations

import errno
import socket

import loan_manager.main as desktop_main
import loan_manager.web_service as web_service
import pytest
from loan_manager import config
from loan_manager.embedded_api import EmbeddedApi
from loan_manager.infrastructure import single_instance
from loan_manager.infrastructure.database.session import DatabaseSession


@pytest.fixture(autouse=True)
def _no_process_slot_left():
    yield
    single_instance.release_for_process()


@pytest.fixture
def other_process():
    """A slot held by "another FinHive" on this data folder."""
    slot = single_instance.claim(config.DATA_DIR)
    yield slot
    slot.release()


def _slots() -> list[str]:
    return sorted(p.name for p in (config.DATA_DIR / ".open").glob("slot-*.lock"))


def _ledger_files() -> list[str]:
    return sorted(p.name for p in config.DB_PATH.parent.glob("loans.db*"))


# ---- the web service --------------------------------------------------------------------------


def test_service_second_with_no_finhive_on_the_port_says_already_open_and_touches_nothing(
    monkeypatch, capsys, other_process
):
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    monkeypatch.setattr(web_service, "bind_loopback", lambda port: pytest.fail("port bound"))
    monkeypatch.setattr(web_service, "finhive_answers", lambda port, timeout=None: False)

    code = web_service.main([], port=8765, open_url=pytest.fail, wait=pytest.fail)

    assert code == 1
    err = capsys.readouterr().err
    assert "FinHive is already open." in err
    assert "then start FinHive Web again" in err
    assert _slots() == [other_process.path.name]
    assert _ledger_files() == []


def test_service_second_with_the_desktop_serving_the_port_opens_it_and_starts_nothing(
    monkeypatch, capsys, other_process
):
    """The SYNC behaviour the README documents (coordinator note): FinHive Web opens the browser on
    the desktop's web app and starts nothing else."""
    monkeypatch.delenv("FINHIVE_DB_PATH", raising=False)
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    monkeypatch.setattr(web_service, "bind_loopback", lambda port: pytest.fail("port bound"))
    monkeypatch.setattr(web_service, "finhive_answers", lambda port, timeout=None: port == 8765)
    opened: list[str] = []

    code = web_service.main(["--open-browser"], port=8765, open_url=opened.append)

    assert code == 0
    assert opened == ["http://127.0.0.1:8765/"]
    assert web_service.already_open_message(8765) in capsys.readouterr().out
    assert _slots() == [other_process.path.name]


def test_service_second_for_a_chosen_ledger_is_refused_not_opened(
    monkeypatch, capsys, other_process
):
    monkeypatch.setenv("FINHIVE_DB_PATH", str(config.DB_PATH.with_name("demo.db")))
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    monkeypatch.setattr(web_service, "finhive_answers", lambda port, timeout=None: True)

    code = web_service.main(["--open-browser"], port=8765, open_url=pytest.fail)

    assert code == 1
    assert "another ledger" in capsys.readouterr().err


def test_a_self_check_service_never_probes_port_0_and_is_refused(
    monkeypatch, capsys, other_process
):
    monkeypatch.setattr(
        web_service, "finhive_answers", lambda port, timeout=None: pytest.fail("probed")
    )
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    assert web_service.main([], port=0, wait=pytest.fail) == 1
    assert "FinHive is already open." in capsys.readouterr().err


def test_the_service_holds_its_slot_through_start_up_and_frees_it_when_it_ends(
    monkeypatch, capsys
):
    from loan_manager.api.lifecycle import StartupError

    seen: list[bool] = []

    def start_up():
        seen.append(single_instance.process_slot() is not None)
        with pytest.raises(single_instance.AlreadyOpenError):
            single_instance.claim(config.DATA_DIR)  # a second FinHive now would be refused
        raise StartupError("the encryption key is not usable (KeyConfigurationError)")

    monkeypatch.setattr(web_service, "start_up", start_up)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    assert web_service.main([], port=port, wait=pytest.fail) == 1
    assert seen == [True]
    assert single_instance.process_slot() is None
    assert _slots() == []


def test_a_slot_folder_that_cannot_be_used_refuses_with_the_error_type_only(
    monkeypatch, capsys
):
    def broken(data_dir=None):
        raise PermissionError(errno.EACCES, f"denied: {config.DATA_DIR}")

    monkeypatch.setattr(single_instance, "claim_for_process", broken)
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))

    assert web_service.main([], port=8765, wait=pytest.fail) == 1
    err = capsys.readouterr().err
    assert "PermissionError" in err
    assert str(config.DATA_DIR) not in err


class _FakeApp:
    def __init__(self):
        self.state = type("State", (), {})()


def test_the_service_first_then_a_desktop_style_claim_is_refused_while_it_serves(
    monkeypatch,
):
    """The service holds the slot while it serves, not only while it starts."""
    DatabaseSession.initialize(config.DB_PATH)
    states: list[bool] = []

    class FakeService:
        def __init__(self, container, sock, **_kwargs):
            self.port = sock.getsockname()[1]

        def run(self):
            try:
                single_instance.claim(config.DATA_DIR)
            except single_instance.AlreadyOpenError:
                states.append(True)

        def stop(self):
            pass

    class FakeContainer:
        def shutdown(self):
            pass

    monkeypatch.setattr(web_service, "start_up", lambda: (FakeContainer(), False))
    monkeypatch.setattr(web_service, "WebService", FakeService)
    # the key gate (lane KEY) builds the app around the Container: no app for a fake one
    monkeypatch.setattr("loan_manager.api.app.create_embedded_app", lambda *a, **k: _FakeApp())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    assert web_service.main([], port=port) == 0
    assert states == [True]
    assert _slots() == []


# ---- the desktop ------------------------------------------------------------------------------


def test_desktop_second_prints_the_one_sentence_and_what_to_do_then_quits_untouched(
    monkeypatch, capsys, other_process
):
    monkeypatch.setattr(desktop_main, "setup_logging", lambda: pytest.fail("logging opened"))
    monkeypatch.setattr(
        DatabaseSession, "initialize", classmethod(lambda cls, *a: pytest.fail("ledger opened"))
    )

    with pytest.raises(SystemExit) as stopped:
        desktop_main.main([])

    assert stopped.value.code == 1
    err = capsys.readouterr().err
    assert err.strip().splitlines()[0] == "FinHive is already open."
    assert err.strip() == desktop_main.DESKTOP_ALREADY_OPEN.strip()
    assert "What to do:" in err
    assert _slots() == [other_process.path.name]
    assert _ledger_files() == []


def test_desktop_claims_its_slot_before_the_log_or_the_ledger_and_frees_it_at_the_end(
    monkeypatch,
):
    held: list[bool] = []

    class Stop(Exception):
        pass

    def setup_logging():
        held.append(single_instance.process_slot() is not None)
        raise Stop

    monkeypatch.setattr(desktop_main, "setup_logging", setup_logging)
    with pytest.raises(Stop):
        desktop_main.main([])

    assert held == [True]
    assert single_instance.process_slot() is None
    assert _slots() == []


def test_desktop_with_an_unusable_data_folder_refuses_with_the_type_only(
    monkeypatch, capsys
):
    def broken(data_dir=None):
        raise PermissionError(errno.EACCES, f"denied: {config.DATA_DIR}")

    monkeypatch.setattr(single_instance, "claim_for_process", broken)
    monkeypatch.setattr(desktop_main, "setup_logging", lambda: pytest.fail("logging opened"))

    with pytest.raises(SystemExit) as stopped:
        desktop_main.main([])

    assert stopped.value.code == 1
    err = capsys.readouterr().err
    assert "PermissionError" in err
    assert str(config.DATA_DIR) not in err


def test_desktop_first_then_the_service_with_the_desktops_api_opens_the_browser(
    monkeypatch, capsys
):
    """Desktop first: its slot is held and its API serves the port; the service opens that."""
    monkeypatch.delenv("FINHIVE_DB_PATH", raising=False)
    from loan_manager.container import Container

    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    desktop_slot = single_instance.claim(config.DATA_DIR)
    desktop = EmbeddedApi(container, port=0)
    assert desktop.start() == "started" and desktop.wait_started()
    monkeypatch.setattr(web_service, "start_up", lambda: pytest.fail("start-up ran"))
    opened: list[str] = []
    port = desktop.port
    try:
        code = web_service.main(["--open-browser"], port=port, open_url=opened.append)
    finally:
        desktop.stop()
        container.shutdown()
        desktop_slot.release()

    assert code == 0
    assert opened == [f"http://127.0.0.1:{port}/"]


# ---- the headless app (`uvicorn loan_manager.api.app:app`) -------------------------------------


def test_the_headless_app_holds_a_slot_while_it_serves_and_frees_it_when_it_stops():
    """Review N1: the headless lifespan claims this process's slot when no `web_service` claimed
    one, so its rotation sees another FinHive (and is not refused for holding none)."""
    from fastapi.testclient import TestClient
    from loan_manager.api.app import create_app

    held: list[bool] = []
    with TestClient(create_app()):
        held.append(single_instance.process_slot() is not None)
        with pytest.raises(single_instance.AlreadyOpenError):
            single_instance.claim(config.DATA_DIR)  # a second FinHive now would be refused
    assert held == [True]
    assert single_instance.process_slot() is None
    assert _slots() == []


def test_the_headless_app_keeps_a_slot_the_service_claimed():
    """`web_service.main` claimed first: the lifespan uses its slot and leaves it to the service."""
    from fastapi.testclient import TestClient
    from loan_manager.api.app import create_app

    slot = single_instance.claim_for_process(config.DATA_DIR)
    with TestClient(create_app()):
        assert single_instance.process_slot() is slot
    assert single_instance.process_slot() is slot


def test_the_headless_app_refuses_to_start_while_another_finhive_is_open(other_process):
    from fastapi.testclient import TestClient
    from loan_manager.api.app import create_app
    from loan_manager.api.lifecycle import StartupError

    app = create_app()
    with pytest.raises(StartupError, match="FinHive is already open"), TestClient(app):
        pytest.fail("served")
    assert app.state.container is None
    assert single_instance.process_slot() is None
    assert _slots() == [other_process.path.name]
    assert _ledger_files() == []
