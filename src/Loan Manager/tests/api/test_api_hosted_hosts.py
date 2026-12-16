"""Lane H-FIX1, slice 2 (H1 threat model T1): the allowed hosts in hosted mode.

Outside hosted mode the Host guard answers only to the loopback names. In hosted mode its names
come from `FINHIVE_ALLOWED_HOSTS` (comma separated); a hosted service with no list refuses to
start, with a plain message.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import app as api_app
from loan_manager.api.app import create_embedded_app
from loan_manager.api.lifecycle import StartupError
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

HOST = "finhive-api-abc123-uc.a.run.app"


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
def hosted_env(monkeypatch):
    for name in (config.HOSTED_ENV, config.ALLOWED_HOSTS_ENV):
        monkeypatch.delenv(name, raising=False)

    def set_up(hosts: str | None, hosted: bool = True) -> None:
        if hosted:
            monkeypatch.setenv(config.HOSTED_ENV, "1")
        if hosts is not None:
            monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, hosts)

    return set_up


def _get(app, host: str):
    return TestClient(app, base_url=f"http://{host}").get("/api/admin/health")


def test_a_listed_host_passes(desktop_container, hosted_env):
    hosted_env(f"other.example, {HOST}")
    app = create_embedded_app(desktop_container)
    assert _get(app, HOST).status_code == 200
    assert _get(app, "other.example").status_code == 200


def test_the_match_ignores_case_and_a_listed_host_with_a_port_is_its_own_entry(
    desktop_container, hosted_env
):
    hosted_env(f"{HOST.upper()}, edge.example:8443")
    app = create_embedded_app(desktop_container)
    assert _get(app, HOST).status_code == 200
    assert _get(app, "edge.example:8443").status_code == 200
    assert _get(app, "edge.example").status_code == 400


def test_an_unlisted_host_gets_400_before_routing(desktop_container, hosted_env):
    hosted_env(HOST)
    app = create_embedded_app(desktop_container)
    got = _get(app, "attacker.example")
    assert got.status_code == 400
    assert got.json()["code"] == "bad_host"
    assert "ledger_revision" not in got.text


def test_hosted_mode_answers_to_no_loopback_name_unless_it_is_listed(
    desktop_container, hosted_env
):
    hosted_env(HOST)
    app = create_embedded_app(desktop_container)
    for name in ("localhost", "127.0.0.1", "[::1]", "localhost:8765"):
        assert _get(app, name).status_code == 400, name


@pytest.mark.parametrize("hosts", [None, "", "  ", " , ,"])
def test_hosted_mode_with_no_list_refuses_to_start_with_a_plain_message(
    desktop_container, hosted_env, hosts
):
    hosted_env(hosts)
    with pytest.raises(StartupError) as refused:
        create_embedded_app(desktop_container)
    assert str(refused.value) == api_app.HOSTED_NO_HOSTS
    assert "FINHIVE_ALLOWED_HOSTS" in str(refused.value)


def test_outside_hosted_mode_only_localhost_answers_and_the_list_is_ignored(
    desktop_container, hosted_env
):
    hosted_env(HOST, hosted=False)  # a list in the environment, hosted mode off
    app = create_embedded_app(desktop_container, port=8765)
    assert _get(app, "localhost:8765").status_code == 200
    assert _get(app, "127.0.0.1").status_code == 200
    assert _get(app, HOST).status_code == 400


def test_outside_hosted_mode_no_list_is_needed_to_start(desktop_container, hosted_env):
    hosted_env(None, hosted=False)
    create_embedded_app(desktop_container)  # does not raise


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, None),
        ({"FINHIVE_ALLOWED_HOSTS": "a.example"}, None),  # hosted mode off
        ({"FINHIVE_HOSTED": "1"}, frozenset()),
        ({"FINHIVE_HOSTED": "1", "FINHIVE_ALLOWED_HOSTS": " A.example ,b.example,, "},
         frozenset({"a.example", "b.example"})),
    ],
)
def test_the_allowed_hosts_setting(env, expected):
    assert config.hosted_allowed_hosts(env) == expected
