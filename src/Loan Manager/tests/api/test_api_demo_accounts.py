"""Q208 item 5 (lane WEBONLY): `demo-reset` keeps the accounts usable.

The fault from the owner's Windows test: the accounts live in the data folder and the memberships
in the ledger, so a reseeded demo ledger answered every sign-in with "no access". A demo ledger
kept outside the data folder now has its own accounts beside it, and a reseed carries its
memberships over. These run what the launchers run: the demo seeder, then the service on it.
"""

from __future__ import annotations

import contextlib
import json
import secrets

import loan_manager.config as config
import loan_manager.infrastructure.database.session as session_module
import pytest
from fastapi.testclient import TestClient
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.seed import demo_seed

EMAIL = "owner@example.com"
COOKIE = {"X-FinHive-Session": "cookie"}

pytestmark = pytest.mark.sqlite_only("demo ledgers are SQLite files beside a data folder")


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    demo_db = tmp_path / "finhive-demo" / "demo.db"
    real_db = config.DB_PATH
    password = secrets.token_urlsafe(16)

    demo_db.parent.mkdir(parents=True)  # the launchers make the folder
    real_db.parent.mkdir(parents=True, exist_ok=True)

    def point_at(path) -> None:
        monkeypatch.setattr(config, "DB_PATH", path)
        monkeypatch.setattr(session_module, "DB_PATH", path)

    def seed(*extra: str) -> None:
        point_at(real_db)  # the launchers seed with FINHIVE_DB_PATH unset
        assert demo_seed.main(["--db", str(demo_db), *extra]) == 0

    @contextlib.contextmanager
    def service(path):
        point_at(path)
        DatabaseSession.initialize(path)
        container = Container()
        app = create_app(container, extra_routers=service_routers())
        try:
            yield TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8765")
        finally:
            container.shutdown()

    class Launcher:
        pass

    made = Launcher()
    made.demo_db, made.real_db, made.password = demo_db, real_db, password
    made.seed, made.service = seed, service
    return made


def _setup(client, password):
    return client.post(
        "/api/auth/setup", json={"email": EMAIL, "password": password}, headers=COOKIE
    )


def _role(client, password) -> str | None:
    got = client.post("/api/auth/token", json={"email": EMAIL, "password": password})
    if got.status_code != 200:
        return f"sign-in {got.status_code}"
    token = {"Authorization": f"Bearer {got.json()['access_token']}"}
    me = client.get("/api/me", headers=token)
    return me.json().get("role") or me.json().get("code")


def test_demo_reset_then_sign_in(launcher):
    launcher.seed()
    with launcher.service(launcher.demo_db) as client:
        assert _setup(client, launcher.password).status_code == 204

    launcher.seed("--replace")  # demo-reset

    with launcher.service(launcher.demo_db) as client:
        assert _role(client, launcher.password) == "owner"
        assert client.get("/api/auth/setup").json() == {"needed": False}


def test_an_owner_made_on_the_demo_does_not_take_the_real_ledgers_first_start(launcher):
    launcher.seed()
    with launcher.service(launcher.demo_db) as client:
        assert _setup(client, launcher.password).status_code == 204

    with launcher.service(launcher.real_db) as client:
        assert client.get("/api/auth/setup").json() == {"needed": True}


def test_a_demo_started_after_the_real_owner_offers_its_own_owner(launcher):
    with launcher.service(launcher.real_db) as client:
        assert _setup(client, launcher.password).status_code == 204
    launcher.seed()

    with launcher.service(launcher.demo_db) as client:
        assert client.get("/api/auth/setup").json() == {"needed": True}
        assert _setup(client, launcher.password).status_code == 204
        assert _role(client, launcher.password) == "owner"

    accounts = json.loads((launcher.demo_db.parent / "auth" / "accounts.json").read_text())
    assert [a["email"] for a in accounts["accounts"]] == [EMAIL]


def test_a_real_ledger_named_by_finhive_db_path_keeps_the_data_folders_accounts(launcher, tmp_path):
    elsewhere = tmp_path / "elsewhere" / "loans.db"
    elsewhere.parent.mkdir()

    with launcher.service(elsewhere) as client:
        assert _setup(client, launcher.password).status_code == 204

    assert (config.DATA_DIR / "auth" / "accounts.json").exists()
    assert not (elsewhere.parent / "auth").exists()


def test_the_account_command_uses_the_same_accounts_as_the_demo_service(launcher, monkeypatch):
    from loan_manager.infrastructure.auth import seed as account_command

    launcher.seed()
    monkeypatch.setattr(config, "DB_PATH", launcher.demo_db)
    monkeypatch.setattr(account_command.getpass, "getpass", lambda _p: launcher.password)

    assert account_command.main([]) == 0

    assert (launcher.demo_db.parent / "auth" / "accounts.json").exists()
    assert not (config.DATA_DIR / "auth" / "accounts.json").exists()


def test_a_reseed_carries_every_membership_and_nothing_is_read_from_a_refused_target(launcher):
    launcher.seed()
    with launcher.service(launcher.demo_db):
        repo = Container().memberships()
        repo.add(Membership("u1", "o1", "Org", Role.OWNER, True))
        repo.add(Membership("u2", "o1", "Org", Role.VIEWER, False))

    launcher.seed("--replace")

    with launcher.service(launcher.demo_db):
        kept = Container().memberships().members_of("o1")
    assert sorted((m.user_id, m.role, m.active) for m in kept) == [
        ("u1", Role.OWNER, True),
        ("u2", Role.VIEWER, False),
    ]


def test_the_demo_the_windows_test_left_says_how_to_get_back_in(launcher, monkeypatch):
    """There the account command ran on the demo ledger while accounts lived in the data folder:
    demo.db has members, and the demo's own folder has no account."""
    from loan_manager.infrastructure.auth import seed as account_command
    from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider

    launcher.seed()
    with launcher.service(launcher.demo_db):
        account_command.seed(
            LocalIdentityProvider(config.DATA_DIR / "auth", DatabaseSession.get_session),
            Container().memberships(),
            lambda _prompt: launcher.password,
            out=lambda _line: None,
        )
    launcher.seed("--replace")  # demo-reset keeps those members, and must not be a dead end

    with launcher.service(launcher.demo_db) as client:
        assert client.get("/api/auth/setup").json() == {
            "needed": False,
            "no_sign_in": True,
            "demo": True,
        }

    monkeypatch.setattr(config, "DB_PATH", launcher.demo_db)
    monkeypatch.setattr(account_command.getpass, "getpass", lambda _p: launcher.password)
    assert account_command.main([]) == 0

    with launcher.service(launcher.demo_db) as client:
        assert client.get("/api/auth/setup").json() == {"needed": False}
        signed = client.post(
            "/api/auth/token",
            json={"email": "owner@finhive.local", "password": launcher.password},
        )
        assert signed.status_code == 200
