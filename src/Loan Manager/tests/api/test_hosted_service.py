"""Lane DEMO-CLOUD, slice 1: `loan_manager.hosted_service`, the container's entry point.

It starts only in hosted mode, needs the allowed hosts before anything seeds or opens, and serves
`create_embedded_app`: the Host guard answers the listed names only. `serve` (the real uvicorn on
every interface) is not run here; the tests hand `main` a `run` that drives the app in process.
"""

from __future__ import annotations

import base64

import loan_manager.hosted_service as hosted_service
import pytest
from fastapi.testclient import TestClient
from loan_manager import config

HOST = "finhive-api-abc123-uc.a.run.app"
KEY = base64.b64encode(b"\x29" * 32).decode()
PASSWORD = "Demo-Cloud-Pass-2026"  # noqa: S105 - a fake password in a test


@pytest.fixture
def env(monkeypatch):
    for name in (
        config.HOSTED_ENV,
        config.ALLOWED_HOSTS_ENV,
        config.GO_LIVE_ENV,
        config.PROXY_KEY_ENV,
        "FINHIVE_DEMO_EPHEMERAL",
        "FINHIVE_DEMO_PASSWORD",
        "FINHIVE_KEY_VERSION",
        "FINHIVE_MASTER_KEY_V1",
        "PORT",
    ):
        monkeypatch.delenv(name, raising=False)

    def set_up(**values: str) -> None:
        for name, value in values.items():
            monkeypatch.setenv(name, value)

    return set_up


def _cloud_env(env, **extra: str) -> None:
    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=HOST,
        FINHIVE_PROXY_KEY="k" * 20,
        FINHIVE_DEMO_EPHEMERAL="1",
        FINHIVE_DEMO_PASSWORD=PASSWORD,
        FINHIVE_KEY_VERSION="1",
        FINHIVE_MASTER_KEY_V1=KEY,
        **extra,
    )


def test_it_refuses_to_start_outside_hosted_mode(env, capsys):
    ran: list[int] = []
    assert hosted_service.main([], run=lambda app, port: ran.append(port)) == 1
    assert hosted_service.NOT_HOSTED in capsys.readouterr().err
    assert ran == []
    assert not config.DB_PATH.exists()  # nothing opened


def test_hosted_mode_with_no_allowed_hosts_refuses_before_anything_is_seeded(env, capsys):
    env(FINHIVE_HOSTED="1", FINHIVE_DEMO_EPHEMERAL="1", FINHIVE_DEMO_PASSWORD=PASSWORD)
    assert hosted_service.main([], run=lambda app, port: None) == 1
    assert "FINHIVE_ALLOWED_HOSTS" in capsys.readouterr().err
    assert not config.DB_PATH.exists()


@pytest.mark.parametrize("bad", ["abc", "0", "70000", "-1", "80 80"])
def test_a_port_that_is_not_a_port_is_refused(env, capsys, bad):
    _cloud_env(env, PORT=bad)
    assert hosted_service.main([], run=lambda app, port: None) == 1
    assert "PORT" in capsys.readouterr().err


def test_the_port_is_dollar_port_or_8080():
    assert hosted_service.port_from({}) == 8080
    assert hosted_service.port_from({"PORT": "8123"}) == 8123


@pytest.mark.sqlite_only("the ephemeral demo start seeds a ledger file on the container's disk; Postgres has none")
def test_it_serves_the_demo_app_behind_the_host_guard(env):
    _cloud_env(env, PORT="8123")
    seen: dict = {}

    def run(app, port):
        seen["port"] = port
        listed = TestClient(app, base_url=f"http://{HOST}").get("/api/admin/health")
        other = TestClient(app, base_url="http://attacker.example").get("/api/admin/health")
        docs = TestClient(app, base_url=f"http://{HOST}").get("/api/docs")
        seen.update(listed=listed.status_code, other=other.status_code, docs=docs.status_code)
        signed = TestClient(app, base_url=f"http://{HOST}").post(
            "/api/auth/token", json={"email": "owner@finhive.local", "password": PASSWORD}
        )
        seen["sign_in"] = signed.status_code

    assert hosted_service.main([], run=run) == 0
    assert seen == {"port": 8123, "listed": 200, "other": 400, "docs": 404, "sign_in": 200}


def test_a_refusal_during_start_up_is_a_plain_message_and_exit_1(env, capsys):
    _cloud_env(env, FINHIVE_GO_LIVE="1")  # the ephemeral demo cannot run with go-live
    assert hosted_service.main([], run=lambda app, port: None) == 1
    err = capsys.readouterr().err
    assert "FINHIVE_GO_LIVE" in err
    assert PASSWORD not in err and KEY not in err


@pytest.mark.sqlite_only("the ephemeral demo start seeds a ledger file on the container's disk; Postgres has none")
def test_the_slot_and_the_container_are_released_when_it_stops(env):
    from loan_manager.infrastructure import single_instance

    _cloud_env(env)
    assert hosted_service.main([], run=lambda app, port: None) == 0
    assert single_instance.process_slot() is None


@pytest.mark.sqlite_only("the ephemeral demo start seeds a ledger file on the container's disk; Postgres has none")
def test_a_slot_file_left_by_a_killed_process_does_not_block_a_new_cloud_run_instance(env):
    """Lane HFIX-FU, item 10 (queue task 5). A new Cloud Run instance is a fresh container, so
    its data folder is empty. Even with a slot file and a gate file from a process that was
    killed (a restarted container on the same disk, say), the OS dropped the killed process's
    lock: the file is only a file, the start finds it unlocked, deletes it and goes on. The
    deploy flag `--max-instances 1` is the guard against two instances: each has its own disk,
    so no slot file could ever stop the second one."""
    from loan_manager.infrastructure import single_instance

    _cloud_env(env)
    folder = config.DATA_DIR / single_instance.SLOT_FOLDER
    folder.mkdir(parents=True)
    stale = folder / "slot-4242-deadbeef.lock"
    stale.write_bytes(b"")
    (folder / single_instance.GATE_NAME).write_bytes(b"")
    started: list[bool] = []
    assert hosted_service.main([], run=lambda app, port: started.append(True)) == 0
    assert started == [True]
    assert not stale.exists()  # cleared by the start
    assert single_instance.process_slot() is None


def test_a_slot_that_a_live_process_holds_still_refuses_a_second_start(env, capsys):
    """The other half: the slot does its job when a process really holds it."""
    from loan_manager.infrastructure import single_instance

    _cloud_env(env)
    holder = single_instance.claim(config.DATA_DIR)
    try:
        assert hosted_service.main([], run=lambda app, port: None) == 1
        assert "single-instance slot" in capsys.readouterr().err
    finally:
        holder.release()
