"""Lane DEMO-CLOUD, slice 1: `finhive_app.hosted_service`, the container's entry point.

It starts only in hosted mode, needs the allowed hosts before anything seeds or opens, and serves
`create_embedded_app`: the Host guard answers the listed names only. `serve` (the real uvicorn on
every interface) is not run here; the tests hand `main` a `run` that drives the app in process.
"""

from __future__ import annotations

import base64

import finhive_app.hosted_service as hosted_service
import pytest
from fastapi.testclient import TestClient
from finhive_app import config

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


@pytest.mark.sqlite_only("the ephemeral demo seeds a ledger file: SQLite only")
def test_it_serves_the_demo_app_behind_the_host_guard(env):
    _cloud_env(env, PORT="8123")
    seen: dict = {}
    site = {"X-FinHive-Proxy-Key": "k" * 20}  # what the Pages Function sends

    def run(app, port):
        seen["port"] = port
        listed = TestClient(app, base_url=f"http://{HOST}", headers=site).get("/api/admin/health")
        other = TestClient(app, base_url="http://attacker.example", headers=site).get(
            "/api/admin/health"
        )
        docs = TestClient(app, base_url=f"http://{HOST}", headers=site).get("/api/docs")
        seen.update(listed=listed.status_code, other=other.status_code, docs=docs.status_code)
        signed = TestClient(app, base_url=f"http://{HOST}", headers=site).post(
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


@pytest.mark.sqlite_only("the ephemeral demo seeds a ledger file: SQLite only")
def test_the_slot_and_the_container_are_released_when_it_stops(env):
    from finhive_app.infrastructure import single_instance

    _cloud_env(env)
    assert hosted_service.main([], run=lambda app, port: None) == 0
    assert single_instance.process_slot() is None


@pytest.mark.sqlite_only("the ephemeral demo seeds a ledger file: SQLite only")
def test_a_slot_file_left_by_a_killed_process_does_not_block_a_new_cloud_run_instance(env):
    """Lane HFIX-FU, item 10 (queue task 5). A new Cloud Run instance is a fresh container, so
    its data folder is empty. Even with a slot file and a gate file from a process that was
    killed (a restarted container on the same disk, say), the OS dropped the killed process's
    lock: the file is only a file, the start finds it unlocked, deletes it and goes on. The
    deploy flag `--max-instances 1` is the guard against two instances: each has its own disk,
    so no slot file could ever stop the second one."""
    from finhive_app.infrastructure import single_instance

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
    from finhive_app.infrastructure import single_instance

    _cloud_env(env)
    holder = single_instance.claim(config.DATA_DIR)
    try:
        assert hosted_service.main([], run=lambda app, port: None) == 1
        assert "single-instance slot" in capsys.readouterr().err
    finally:
        holder.release()


# ---- calls that go around Cloudflare, straight to the run.app address ---------------------------

SIGN_IN = {"email": "owner@finhive.local", "password": PASSWORD}


def _serve_and(env, use) -> None:
    """Start the real entry point on the demo and hand `use(client)` a client of what it serves."""
    _cloud_env(env)
    failed: list[BaseException] = []

    def run(app, _port):
        try:
            use(TestClient(app, base_url=f"http://{HOST}"))
        except BaseException as exc:  # noqa: BLE001 - `main` would turn it into an exit code
            failed.append(exc)

    assert hosted_service.main([], run=run) == 0
    if failed:
        raise failed[0]


@pytest.mark.sqlite_only("the ephemeral demo seeds a ledger file: SQLite only")
@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("X-FinHive-Proxy-Key", "wrong" * 4)],
        [("X-FinHive-Proxy-Key", "")],
        [("X-FinHive-Proxy-Key", "k" * 20), ("X-FinHive-Proxy-Key", "k" * 20)],
        [("CF-Connecting-IP", "203.0.113.7"), ("X-FinHive-Client-IP", "203.0.113.7")],
    ],
)
def test_a_direct_call_without_the_proxy_key_is_refused(env, headers):
    def use(client):
        for method, path in (
            ("POST", "/api/auth/token"),
            ("GET", "/api/auth/setup"),
            ("GET", "/api/me"),
            ("GET", "/api/admin/health/"),
            ("POST", "/api/admin/health"),
            ("GET", "/api/internal/purge"),
            ("GET", "/"),
        ):
            got = client.request(method, path, json=SIGN_IN, headers=headers)
            assert (got.status_code, got.json()["code"]) == (403, "direct_call_refused"), path
            assert got.headers["cache-control"] == "no-store"
            assert got.headers["x-content-type-options"] == "nosniff"

    _serve_and(env, use)


@pytest.mark.sqlite_only("the ephemeral demo seeds a ledger file: SQLite only")
def test_the_health_check_and_the_scheduler_still_call_directly(env):
    def use(client):
        assert client.get("/api/admin/health").json()["status"] == "ok"
        # Cloud Scheduler has a Google token and no proxy key: the route itself decides (closed
        # here, because no audience is set).
        assert client.post("/api/internal/purge").json()["code"] == "forbidden"

    _serve_and(env, use)


# ---- the three shared demo accounts stay as they are --------------------------------------------


@pytest.mark.sqlite_only("the ephemeral demo seeds a ledger file: SQLite only")
def test_the_demo_says_that_it_is_one(env):
    def use(client):
        got = client.get("/api/auth/setup", headers={"X-FinHive-Proxy-Key": "k" * 20})
        assert got.json() == {"needed": False, "demo": True}

    _serve_and(env, use)


@pytest.mark.sqlite_only("the ephemeral demo seeds a ledger file: SQLite only")
def test_a_demo_visitor_cannot_change_or_switch_off_a_shared_account(env):
    def use(client):
        client.headers["X-FinHive-Proxy-Key"] = "k" * 20
        token = client.post("/api/auth/token", json=SIGN_IN).json()["access_token"]
        owner = {"Authorization": f"Bearer {token}"}
        own = {"current_password": PASSWORD}
        team = client.get("/api/account/team", headers=owner).json()["members"]
        others = [m["user_id"] for m in team if m["role"] != "owner"]
        assert len(others) == 2
        paths = ["/api/account/password", "/api/account/password/saved"]
        paths += [f"/api/account/team/{i}/{what}" for i in others for what in ("password", "off")]
        for path in paths:
            got = client.post(path, json=own, headers=owner)
            assert (got.status_code, got.json()["code"]) == (403, "demo_account_fixed"), path
        for name in ("owner", "bookkeeper", "viewer"):  # the client's password still opens all
            body = {"email": f"{name}@finhive.local", "password": PASSWORD}
            assert client.post("/api/auth/token", json=body).status_code == 200, name
        # Without a sign-in the answer is the usual one.
        assert client.post("/api/account/password", json=own).status_code == 401

        # The team screen still works on a member the visitor adds.
        added = client.post(
            "/api/account/team",
            json={**own, "email": "new@finhive.local", "role": "viewer"},
            headers=owner,
        )
        assert added.status_code == 201
        team = client.get("/api/account/team", headers=owner).json()["members"]
        (new,) = [m["user_id"] for m in team if m["email"] == "new@finhive.local"]
        body = {"email": "new@finhive.local", "password": added.json()["password"]}
        theirs = client.post("/api/auth/token", json=body).json()["access_token"]
        changed = client.post(
            "/api/account/password",
            json={"current_password": body["password"]},
            headers={"Authorization": f"Bearer {theirs}"},
        )
        assert changed.status_code == 200
        off = client.post(f"/api/account/team/{new}/off", json=own, headers=owner)
        assert off.status_code == 204

    _serve_and(env, use)
