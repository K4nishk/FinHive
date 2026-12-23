"""Wave 4, lane W4-0: the API served in process, on loopback, from a given Container.

`EmbeddedApi` runs the real uvicorn in a background thread (the browser journeys and these tests
use it), and `create_embedded_app` is the app the web service serves too. These tests use the real
server and the real Container on a throwaway ledger (conftest has already pointed every data path
at tmp_path), on a free loopback port instead of 8765.
"""

from __future__ import annotations

import errno
import logging
import socket
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import loan_manager.api.app as api_app
import loan_manager.embedded_api as lifecycle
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
def local_container():
    """A Container as the start-up leaves it: ledger open, upgraded, metrics on."""
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    container.start_metrics()
    yield container
    container.shutdown()


@pytest.fixture
def api(local_container):
    started: list[EmbeddedApi] = []

    def make(**kwargs) -> EmbeddedApi:
        kwargs.setdefault("port", _free_port())
        built = EmbeddedApi(local_container, **kwargs)
        started.append(built)
        return built

    yield make
    for built in started:
        built.stop()


def _get(port: int, path: str) -> httpx.Response:
    return httpx.get(f"http://127.0.0.1:{port}{path}", timeout=10)


# ---- it serves, from the Container it was given ----------------------------------------------


def test_the_embedded_api_answers_health_with_the_ledgers_head_revision(api):
    server = api()

    assert server.start() == "started"
    assert server.wait_started()

    health = _get(server.port, "/api/admin/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["ledger_revision"] == "0016_ask_usage"


def test_the_embedded_app_uses_the_given_container_and_metrics_writer(local_container):
    app = create_embedded_app(local_container)

    assert app.state.container is local_container
    assert app.state.metrics is local_container.metrics_store()  # one metrics writer


def test_starting_the_embedded_api_never_upgrades_the_ledger_again(
    api, local_container, monkeypatch
):
    calls: list[str] = []
    monkeypatch.setattr(Container, "upgrade_ledger", lambda self: calls.append("upgrade"))
    monkeypatch.setattr(api_app, "start_runtime", lambda app: calls.append("start_runtime"))
    server = api()

    assert server.start() == "started" and server.wait_started()
    assert _get(server.port, "/api/admin/health").status_code == 200

    assert calls == []


def test_the_recovery_finding_of_start_up_reaches_the_health_route(api):
    server = api(recovery_pending=True)

    assert server.start() == "started" and server.wait_started()

    assert _get(server.port, "/api/admin/health").json()["recovery_pending"] is True


def test_the_api_signs_a_user_in_and_reads_the_opened_ledger(api, local_container):
    import secrets

    from loan_manager.application.interfaces.identity import Membership, Role

    provider = local_container.identity_provider()
    password = secrets.token_urlsafe(16)
    uid = provider.add_account("owner@finhive.local", password)
    local_container.memberships().add(Membership(uid, "org-1", "Test Org", Role.OWNER, True))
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
def test_a_host_other_than_127_0_0_1_is_refused_when_the_object_is_built(host, local_container):
    with pytest.raises(ValueError, match="127.0.0.1 only"):
        EmbeddedApi(local_container, host=host)


def test_the_listening_socket_is_bound_to_127_0_0_1_and_nothing_else(api):
    server = api()

    assert server.start() == "started"

    assert server._socket.getsockname()[0] == "127.0.0.1"
    # and the real constants the launchers and the docs rely on have not moved
    assert api_app.LOCAL_HOST == "127.0.0.1" and api_app.LOCAL_PORT == 8765


def test_the_default_port_is_8765_on_loopback(local_container):
    assert EmbeddedApi(local_container).requested_port == 8765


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


def test_the_port_in_use_sentence_for_the_real_port_is_the_approved_one():
    assert port_in_use_message(8765) == "Web API not started: port 8765 is in use."


def test_a_socket_failure_other_than_port_in_use_is_reported_not_raised(
    api, monkeypatch, caplog
):
    # EPERM, not EACCES: on Windows the exclusive bind reports a port clash as EACCES, so
    # `_IN_USE` counts EACCES as "in use" there (#139's Windows job).
    def refused(self, port):
        raise PermissionError(
            errno.EPERM, "Permission denied for Ravi Sharma on /Users/x/loans.db"
        )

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


def test_stop_twice_and_stop_without_start_are_both_safe(api, local_container):
    server = api()
    assert server.start() == "started" and server.wait_started()

    assert server.stop() is True
    assert server.stop() is True
    assert EmbeddedApi(local_container).stop() is True


def test_stop_waits_at_most_the_stop_limit_for_a_server_that_will_not_exit(
    local_container, monkeypatch, caplog
):
    release = threading.Event()
    server = EmbeddedApi(local_container, port=0)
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


# ---- #111: a start-up that waited too long for another process's upgrade -----------------------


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


# ---- fix cycle (Opus review of W4-0) ------------------------------------------------------------
# S1: nothing in the API may stop its host. S3: a changing X-Forwarded-For must not defeat the
# 429. S4: only loopback Host names are answered. S5: shared objects are built on the Qt thread.

def test_a_missing_uvicorn_leaves_start_failed_and_the_log_holds_the_error_type_only(
    api, monkeypatch, caplog
):
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    server = api()

    with caplog.at_level(logging.DEBUG):
        assert server.start() == "failed"

    assert "ModuleNotFoundError" in caplog.text and "halted" not in caplog.text
    assert server.port is None


def test_an_error_importing_the_api_package_leaves_start_failed_not_raised(
    api, monkeypatch, caplog
):
    monkeypatch.setitem(sys.modules, "loan_manager.api.app", None)
    server = api(port=None)

    with caplog.at_level(logging.DEBUG):
        assert server.start() == "failed"

    assert server.requested_port == 8765  # the fallback, with no import that can fail
    assert "import failed (ModuleNotFoundError)" in caplog.text


def test_an_error_building_the_app_leaves_start_failed_and_the_port_free(api, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("bad router for Ravi Sharma")

    monkeypatch.setattr(api_app, "create_embedded_app", broken)
    server = api()
    port = server.requested_port

    assert server.start() == "failed"

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))  # the socket was closed again


# S3 ---------------------------------------------------------------------------------------------


def test_uvicorn_is_told_to_ignore_proxy_headers(api):
    server = api()
    assert server.start() == "started" and server.wait_started()

    assert server._server.config.proxy_headers is False


def test_a_changing_x_forwarded_for_still_meets_the_429(api):
    from loan_manager.api.middleware import MAX_BODY_REQUESTS

    server = api()
    assert server.start() == "started" and server.wait_started()
    statuses: list[int] = []
    with httpx.Client(base_url=f"http://127.0.0.1:{server.port}", timeout=10) as client:
        for n in range(MAX_BODY_REQUESTS + 10):
            sent = client.post("/api/nothing-here", headers={"X-Forwarded-For": f"10.1.{n}.9"})
            statuses.append(sent.status_code)

    assert statuses.count(429) == 10  # the ten past the limit, whatever the header said
    assert set(statuses) == {404, 429}


# S4 ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["127.0.0.1", "localhost", "[::1]"])
@pytest.mark.parametrize("with_port", [False, True])
def test_the_loopback_host_names_are_answered_with_or_without_the_port(api, name, with_port):
    server = api()
    assert server.start() == "started" and server.wait_started()
    host = f"{name}:{server.port}" if with_port else name

    got = httpx.get(
        f"http://127.0.0.1:{server.port}/api/admin/health", headers={"Host": host}, timeout=10
    )

    assert got.status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "attacker.example",
        "attacker.example:8765",
        "127.0.0.1.evil.example",
        "localhost.evil.example",
        "127.0.0.1:9",
        "0.0.0.0",  # noqa: S104
        "192.168.1.5",
        "",
    ],
)
def test_any_other_host_is_refused_with_400_before_routing(api, host):
    server = api()
    assert server.start() == "started" and server.wait_started()

    got = httpx.get(
        f"http://127.0.0.1:{server.port}/api/admin/health", headers={"Host": host}, timeout=10
    )

    assert got.status_code == 400
    assert got.headers["content-type"].startswith("application/problem+json")
    assert got.json()["code"] == "bad_host"
    assert "ledger_revision" not in got.text  # not even the health answer leaked
    assert got.headers["x-content-type-options"] == "nosniff"


def test_a_rebound_name_gets_400_on_a_sign_in_shaped_post_too(api):
    server = api()
    assert server.start() == "started" and server.wait_started()

    got = httpx.post(
        f"http://127.0.0.1:{server.port}/api/auth/token",
        headers={"Host": "attacker.example"},
        json={"email": "a@b.c", "password": "x"},  # noqa: S106
        timeout=10,
    )

    assert got.status_code == 400  # never 404/401/422: no route saw it


def test_the_in_process_test_client_host_still_works_for_the_plain_app(local_container):
    from fastapi.testclient import TestClient

    plain = TestClient(api_app.create_app(local_container))  # Host: testserver
    assert plain.get("/api/admin/health").status_code == 200

    embedded = TestClient(create_embedded_app(local_container, port=8765))
    assert embedded.get("/api/admin/health").status_code == 400  # `testserver` is not loopback
    named_app = create_embedded_app(local_container, port=8765)
    named = TestClient(named_app, base_url="http://localhost:8765")
    assert named.get("/api/admin/health").status_code == 200


# S5 ---------------------------------------------------------------------------------------------


def test_create_embedded_app_builds_every_shared_object_before_any_request(
    local_container,
):
    c = local_container
    for name in ("_identity_provider_instance", "_memberships_instance", "_spend_meter_instance"):
        assert not hasattr(c, name)  # a fresh Container builds them lazily

    create_embedded_app(c)

    for name in ("_identity_provider_instance", "_memberships_instance", "_spend_meter_instance"):
        assert getattr(c, name, None) is not None, f"{name} is still left to the first request"


def test_concurrent_first_requests_build_nothing_and_never_upgrade_from_a_request_thread(
    api, local_container, monkeypatch
):
    import secrets

    from loan_manager.application.interfaces.identity import Membership, Role
    from loan_manager.infrastructure import alembic_migrations
    from loan_manager.infrastructure.auth import settings as auth_settings

    built: list[str] = []
    upgrades: list[str] = []
    real_build = auth_settings.build_identity_provider
    real_upgrade = alembic_migrations.upgrade_to_head
    monkeypatch.setattr(
        auth_settings,
        "build_identity_provider",
        lambda *a, **k: built.append(threading.current_thread().name) or real_build(*a, **k),
    )
    monkeypatch.setattr(
        alembic_migrations,
        "upgrade_to_head",
        lambda engine: upgrades.append(threading.current_thread().name) or real_upgrade(engine),
    )
    server = api()
    assert server.start() == "started" and server.wait_started()
    provider = local_container.identity_provider()
    password = secrets.token_urlsafe(16)
    uid = provider.add_account("owner@finhive.local", password)
    local_container.memberships().add(Membership(uid, "org-1", "Test Org", Role.OWNER, True))
    token = provider.sign_in("owner@finhive.local", password).access_token
    before = (len(built), len(upgrades))
    gate = threading.Barrier(8)
    answers: list[int] = []

    def first_request() -> None:
        gate.wait()
        got = httpx.get(
            f"http://127.0.0.1:{server.port}/api/me",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
        answers.append(got.status_code)

    threads = [threading.Thread(target=first_request) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert answers == [200] * 8
    assert (len(built), len(upgrades)) == before  # the requests built and upgraded nothing
    assert local_container.identity_provider() is provider  # one provider, as before


def test_embedded_api_binds_and_listens_but_never_connects_out():
    """Review N8: this module sits outside `loan_manager/api/`, where the SSRF guard
    (`test_the_api_package_makes_no_outbound_call`) looks. It may open a listening socket; it must
    not connect anywhere or import an HTTP client."""
    import re
    from pathlib import Path

    source = Path(lifecycle.__file__).read_text(encoding="utf-8")

    assert not re.search(r"\.connect(_ex)?\(|create_connection", source)
    clients = r"^\s*(import|from)\s+(httpx|requests|urllib|aiohttp|http\.client)"
    assert not re.search(clients, source, re.M)
