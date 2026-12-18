"""Lane DEMO-CLOUD, slice 0 (H-Q30): the ephemeral demo start. DEMO ONLY.

In hosted mode, with `FINHIVE_DEMO_EPHEMERAL=1`, start-up seeds the demo ledger and the three demo
accounts into an empty data folder. The master key and the accounts' password come from the
environment. It refuses to run with `FINHIVE_GO_LIVE=1`, without the password, without a key in
the environment and on a ledger that already holds data. Outside hosted mode it does nothing.
"""

from __future__ import annotations

import base64
import logging

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import demo_ephemeral
from loan_manager.api.app import create_app, service_routers
from loan_manager.api.lifecycle import StartupError
from loan_manager.infrastructure.seed.demo_marker import is_demo_ledger

pytestmark = pytest.mark.sqlite_only("the ephemeral demo start seeds a ledger file on the container's disk; Postgres has none")


PASSWORD = "Demo-Cloud-Pass-2026"  # noqa: S105 - a fake password in a test
KEY = base64.b64encode(b"\x37" * 32).decode()
ACCOUNTS = ("owner@finhive.local", "bookkeeper@finhive.local", "viewer@finhive.local")


@pytest.fixture
def cloud(monkeypatch):
    """The environment Cloud Run gives the service; `set_up(**changes)` edits it (None removes)."""
    for name in (
        config.HOSTED_ENV,
        config.GO_LIVE_ENV,
        config.ALLOWED_HOSTS_ENV,
        config.PROXY_KEY_ENV,
        demo_ephemeral.DEMO_EPHEMERAL_ENV,
        demo_ephemeral.DEMO_PASSWORD_ENV,
        *demo_ephemeral.DEMO_ROLE_PASSWORD_ENVS.values(),
        "FINHIVE_KEY_VERSION",
        "FINHIVE_MASTER_KEY_V1",
    ):
        monkeypatch.delenv(name, raising=False)

    def set_up(**changes: str | None) -> None:
        values = {
            config.HOSTED_ENV: "1",
            config.ALLOWED_HOSTS_ENV: "testserver",  # TestClient's own Host
            config.PROXY_KEY_ENV: "k" * 20,
            demo_ephemeral.DEMO_EPHEMERAL_ENV: "1",
            demo_ephemeral.DEMO_PASSWORD_ENV: PASSWORD,
            "FINHIVE_KEY_VERSION": "1",
            "FINHIVE_MASTER_KEY_V1": KEY,
        }
        values.update(changes)
        for name, value in values.items():
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)

    return set_up


def _client() -> TestClient:
    return TestClient(create_app(extra_routers=service_routers()), raise_server_exceptions=False)


def _sign_in(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/api/auth/token", json={"email": email, "password": password})


def test_hosted_ephemeral_on_an_empty_folder_starts_with_the_demo_ledger(cloud):
    cloud()
    assert not config.DB_PATH.exists()
    with _client() as client:
        container = client.app.state.container
        with container.get_uow() as uow:
            assert is_demo_ledger(uow.loan_meta)  # the mark T12 reads
        owner = _sign_in(client, "owner@finhive.local")
        assert owner.status_code == 200
        token = owner.json()["access_token"]
        loans = client.get("/api/loans", headers={"Authorization": f"Bearer {token}"})
        assert loans.status_code == 200
        assert loans.json()["items"], "the seeded demo loans are readable"


@pytest.mark.parametrize("email", ACCOUNTS)
def test_each_demo_account_signs_in_with_the_one_password_and_no_other(cloud, email):
    cloud()
    with _client() as client:
        assert _sign_in(client, email).status_code == 200
        assert _sign_in(client, email, "not-the-demo-password").status_code == 401


ROLE_PASSWORDS = {
    "owner@finhive.local": "Owner-Demo-Pass-2026",  # noqa: S105 - fake passwords in a test
    "bookkeeper@finhive.local": "Bookkeeper-Demo-Pass-2026",  # noqa: S105
    "viewer@finhive.local": "Viewer-Demo-Pass-2026",  # noqa: S105
}


def _one_per_role() -> dict[str, str | None]:
    return {
        demo_ephemeral.DEMO_ROLE_PASSWORD_ENVS[email]: password
        for email, password in ROLE_PASSWORDS.items()
    }


def test_three_role_variables_give_three_passwords(cloud):
    cloud(**_one_per_role(), **{demo_ephemeral.DEMO_PASSWORD_ENV: None})
    with _client() as client:
        for email, password in ROLE_PASSWORDS.items():
            assert _sign_in(client, email, password).status_code == 200
        # the viewer's password does not open the owner account, nor the other way round
        assert (
            _sign_in(
                client, "owner@finhive.local", ROLE_PASSWORDS["viewer@finhive.local"]
            ).status_code
            == 401
        )
        assert (
            _sign_in(
                client, "viewer@finhive.local", ROLE_PASSWORDS["owner@finhive.local"]
            ).status_code
            == 401
        )


def test_the_role_variables_win_over_the_shared_one_when_all_are_set(cloud):
    cloud(**_one_per_role())  # FINHIVE_DEMO_PASSWORD is set too, by the fixture
    with _client() as client:
        assert _sign_in(client, "owner@finhive.local", PASSWORD).status_code == 401
        owner = _sign_in(client, "owner@finhive.local", ROLE_PASSWORDS["owner@finhive.local"])
        assert owner.status_code == 200


def test_with_no_role_variable_the_shared_password_opens_all_three(cloud):
    cloud()  # today's live deploy: FINHIVE_DEMO_PASSWORD only
    with _client() as client:
        for email in ACCOUNTS:
            assert _sign_in(client, email).status_code == 200


@pytest.mark.parametrize("missing", list(ROLE_PASSWORDS))
def test_a_partial_set_refuses_and_seeds_nothing(cloud, missing):
    settings = _one_per_role()
    settings[demo_ephemeral.DEMO_ROLE_PASSWORD_ENVS[missing]] = None
    cloud(**settings)  # the shared password is set too: still a refusal
    with pytest.raises(StartupError) as refused, _client():
        pass
    assert str(refused.value) == demo_ephemeral.PARTIAL_PASSWORDS_STEP
    for name in demo_ephemeral.DEMO_ROLE_PASSWORD_ENVS.values():
        assert name in str(refused.value)
    assert not config.DB_PATH.exists()


def test_one_short_role_password_refuses_and_names_the_settings_not_the_value(cloud):
    settings = _one_per_role()
    settings["FINHIVE_DEMO_PASSWORD_VIEWER"] = "short-one"  # noqa: S105 - a fake password
    cloud(**settings)
    with pytest.raises(StartupError) as refused, _client():
        pass
    assert str(refused.value) == demo_ephemeral.SHORT_ROLE_PASSWORD_STEP
    assert "short-one" not in str(refused.value)
    assert not config.DB_PATH.exists()


def test_no_role_password_is_logged_or_in_a_refusal(cloud, caplog):
    cloud(**_one_per_role())
    with caplog.at_level(logging.DEBUG), _client() as client:
        _sign_in(client, "owner@finhive.local", "wrong-wrong-wrong")
    cloud(**{**_one_per_role(), "FINHIVE_DEMO_PASSWORD_VIEWER": None})
    with caplog.at_level(logging.DEBUG), pytest.raises(StartupError) as refused, _client():
        pass
    everything = caplog.text + str(refused.value)
    assert not any(password in everything for password in ROLE_PASSWORDS.values())


def test_the_accounts_have_their_roles(cloud):
    cloud()
    with _client() as client:
        roles = {}
        for email in ACCOUNTS:
            token = _sign_in(client, email).json()["access_token"]
            me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
            roles[email] = me.json()["role"]
        assert roles == {
            "owner@finhive.local": "owner",
            "bookkeeper@finhive.local": "bookkeeper",
            "viewer@finhive.local": "viewer",
        }


def test_go_live_refuses_the_ephemeral_start_with_a_plain_message(cloud):
    cloud(**{config.GO_LIVE_ENV: "1"})
    with pytest.raises(StartupError) as refused, _client():
        pass
    assert str(refused.value) == demo_ephemeral.GO_LIVE_STEP
    assert "FINHIVE_GO_LIVE" in str(refused.value) and "vanish" in str(refused.value)
    assert not config.DB_PATH.exists()  # nothing was seeded


@pytest.mark.parametrize("password", [None, "", "short-one"])
def test_no_usable_password_refuses_and_seeds_nothing(cloud, password):
    cloud(**{demo_ephemeral.DEMO_PASSWORD_ENV: password})
    with pytest.raises(StartupError) as refused, _client():
        pass
    assert str(refused.value) == demo_ephemeral.NO_PASSWORD_STEP
    assert demo_ephemeral.DEMO_PASSWORD_ENV in str(refused.value)
    assert "short-one" not in str(refused.value)
    assert not config.DB_PATH.exists()


def test_a_master_key_that_is_not_in_the_environment_refuses_and_makes_no_key_file(cloud):
    cloud(FINHIVE_KEY_VERSION=None, FINHIVE_MASTER_KEY_V1=None)
    with pytest.raises(StartupError) as refused, _client():
        pass
    assert str(refused.value).startswith(demo_ephemeral.NO_KEY_STEP)
    assert not config.DB_PATH.exists()
    assert not config.KEY_FILE.exists()  # the hosted key is env-sourced, never a file made here


def test_a_ledger_that_is_already_there_is_never_written_over(cloud):
    cloud()
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.DB_PATH.write_bytes(b"not a database, and not ours to touch")
    with pytest.raises(StartupError) as refused, _client():
        pass
    assert str(refused.value) == demo_ephemeral.NOT_EMPTY_STEP
    assert config.DB_PATH.read_bytes() == b"not a database, and not ours to touch"


def test_outside_hosted_mode_the_setting_does_nothing(cloud):
    cloud(**{config.HOSTED_ENV: None})
    assert demo_ephemeral.demo_ephemeral() is False
    with _client() as client:  # the desktop's own start: a fresh ledger, no seed, no accounts
        with client.app.state.container.get_uow() as uow:
            assert not is_demo_ledger(uow.loan_meta)
        assert _sign_in(client, "owner@finhive.local").status_code == 401
    assert not (config.DATA_DIR / "auth" / "accounts.json").exists()


def test_the_setting_must_be_exactly_one(cloud):
    cloud(**{demo_ephemeral.DEMO_EPHEMERAL_ENV: "true"})
    assert demo_ephemeral.demo_ephemeral() is False
    cloud(**{demo_ephemeral.DEMO_EPHEMERAL_ENV: "1"})
    assert demo_ephemeral.demo_ephemeral() is True


def test_the_password_and_the_key_reach_no_log_line_and_no_refusal(cloud, caplog):
    cloud(**{config.GO_LIVE_ENV: "1"})
    with caplog.at_level(logging.DEBUG), pytest.raises(StartupError) as refused, _client():
        pass
    cloud(**{config.GO_LIVE_ENV: None})
    with caplog.at_level(logging.DEBUG), _client() as client:
        _sign_in(client, "owner@finhive.local")
        _sign_in(client, "owner@finhive.local", "wrong-wrong-wrong")
    everything = caplog.text + str(refused.value)
    assert PASSWORD not in everything
    assert KEY not in everything


def test_the_accounts_file_holds_hashes_not_the_password(cloud):
    cloud()
    with _client():
        pass
    text = (config.DATA_DIR / "auth" / "accounts.json").read_text(encoding="utf-8")
    assert PASSWORD not in text
    assert "argon2" in text


def test_start_runtime_seeds_before_the_ledger_is_opened(cloud, monkeypatch):
    cloud()
    order: list[str] = []
    real = demo_ephemeral.prepare

    def seeding(*args, **kwargs):
        order.append("seed")
        return real(*args, **kwargs)

    monkeypatch.setattr(demo_ephemeral, "prepare", seeding)
    from loan_manager.infrastructure.database.session import DatabaseSession

    initialize = DatabaseSession.initialize
    monkeypatch.setattr(
        DatabaseSession,
        "initialize",
        staticmethod(lambda *a, **k: (order.append("open"), initialize(*a, **k))[1]),
    )
    with _client():
        pass
    assert order == ["seed", "open"]  # the hook lives in start_runtime
