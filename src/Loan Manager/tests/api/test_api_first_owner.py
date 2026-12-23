"""The first owner is made in the browser (Q208, lane WEBONLY). A security boundary.

`GET /api/auth/setup` says whether the screen is needed; `POST /api/auth/setup` makes the owner on
the ledger the service has open. It works once only, on the local (not hosted) service only, from
this PC only, behind the Host and CSRF guards, and never when an account exists.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, create_embedded_app, service_routers
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.container import Container
from loan_manager.infrastructure.auth import local_provider
from loan_manager.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository
from loan_manager.infrastructure.database.session import DatabaseSession

SETUP = "/api/auth/setup"
EMAIL = "first.owner@example.com"
HERE = "http://127.0.0.1:8765"
COOKIE = {"X-FinHive-Session": "cookie"}


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    app = create_app(container, extra_routers=service_routers())
    password = secrets.token_urlsafe(16)

    def client(host: str = "127.0.0.1", base_url: str = HERE) -> TestClient:
        return TestClient(
            app, raise_server_exceptions=False, client=(host, 50000), base_url=base_url
        )

    yield SimpleNamespace(container=container, app=app, client=client, password=password)
    container.shutdown()


def _make(client: TestClient, password: str, email: str = EMAIL, headers=None):
    return client.post(
        SETUP,
        json={"email": email, "password": password},
        headers=COOKIE if headers is None else headers,
    )


def _accounts(stack) -> list[str]:
    path = config.DATA_DIR / "auth" / "accounts.json"
    if not path.exists():
        return []
    import json

    return [a["email"] for a in json.loads(path.read_text())["accounts"]]


def _members(stack) -> list[Membership]:
    repo = stack.container.memberships()
    org = repo.org_of_any()
    return repo.members_of(org[0]) if org else []


def test_a_new_ledger_needs_setup_and_the_owner_can_then_sign_in(stack):
    client = stack.client()
    assert client.get(SETUP).json() == {"needed": True}

    assert _make(client, stack.password).status_code == 204

    assert client.get(SETUP).json() == {"needed": False}
    signed = client.post("/api/auth/token", json={"email": EMAIL, "password": stack.password})
    assert signed.status_code == 200
    token = signed.json()["access_token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["role"] == "owner"
    assert [(m.role, m.active) for m in _members(stack)] == [(Role.OWNER, True)]


def test_the_password_is_stored_only_as_a_hash(stack):
    _make(stack.client(), stack.password)

    assert stack.password not in (config.DATA_DIR / "auth" / "accounts.json").read_text()


def test_it_works_once_only(stack):
    client = stack.client()
    assert _make(client, stack.password).status_code == 204

    again = _make(client, stack.password, email="someone.else@example.com")

    assert again.status_code == 409 and again.json()["code"] == "owner_exists"
    assert _accounts(stack) == [EMAIL]
    assert len(_members(stack)) == 1


@pytest.mark.parametrize("role", [Role.VIEWER, Role.BOOKKEEPER, Role.OWNER])
def test_it_is_refused_when_any_account_exists(stack, role):
    provider = stack.container.identity_provider()
    user_id = provider.add_account("made.before@example.com", stack.password)
    stack.container.memberships().add(Membership(user_id, "org-1", "Org", role, True))
    client = stack.client()

    assert client.get(SETUP).json() == {"needed": False}
    assert _make(client, stack.password).status_code == 409
    assert _accounts(stack) == ["made.before@example.com"]


@pytest.mark.parametrize("active", [True, False])
def test_a_ledger_that_has_a_member_cannot_be_claimed_when_the_accounts_are_gone(stack, active):
    """`auth/` deleted, or only the ledger restored or copied: the ledger is someone's (review
    M2). Getting back in takes the account command, which needs access to the files."""
    stack.container.memberships().add(Membership("gone", "org-old", "Old Org", Role.OWNER, active))
    client = stack.client()

    assert client.get(SETUP).json()["needed"] is False
    got = _make(client, stack.password)

    assert got.status_code == 409 and got.json()["code"] == "owner_exists"
    assert _accounts(stack) == []
    assert [m.user_id for m in _members(stack)] == ["gone"]


def test_an_account_file_that_cannot_be_saved_leaves_no_member_so_setup_can_be_tried_again(
    stack, monkeypatch
):
    """Review N1: the membership is written first; a failed save takes it back."""
    real_write = local_provider._write_private

    def disk_full(path, text):
        if path.name == "accounts.json":
            raise OSError(28, "No space left on device")
        real_write(path, text)

    monkeypatch.setattr(local_provider, "_write_private", disk_full)
    client = stack.client()

    assert _make(client, stack.password).status_code == 500
    assert (_accounts(stack), _members(stack)) == ([], [])
    assert client.get(SETUP).json() == {"needed": True}

    monkeypatch.setattr(local_provider, "_write_private", real_write)
    assert _make(client, stack.password).status_code == 204
    assert [m.role for m in _members(stack)] == [Role.OWNER]


def test_two_calls_at_the_same_time_make_one_owner(stack, monkeypatch):
    real_add = SqlAlchemyMembershipRepository.add

    def slow_add(self, membership):
        time.sleep(0.3)  # both calls are inside the route by now
        real_add(self, membership)

    monkeypatch.setattr(SqlAlchemyMembershipRepository, "add", slow_add)
    stack.container.identity_provider()
    stack.container.memberships()
    gate = threading.Barrier(2)
    answers: list[int] = []

    def call(email: str) -> None:
        client = stack.client()
        gate.wait()
        answers.append(_make(client, stack.password, email=email).status_code)

    threads = [
        threading.Thread(target=call, args=(f"owner{n}@example.com",)) for n in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(answers) == [204, 409]
    assert len(_accounts(stack)) == 1
    assert len(_members(stack)) == 1


def test_hosted_mode_never_offers_or_makes_an_owner(stack, monkeypatch):
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    client = stack.client()

    assert client.get(SETUP).json() == {"needed": False}
    assert _make(client, stack.password).status_code == 404
    assert _accounts(stack) == [] and _members(stack) == []


@pytest.mark.parametrize(
    ("host", "base_url", "extra"),
    [
        ("10.0.0.7", HERE, {}),
        ("192.168.1.20", HERE, {}),
        ("127.0.0.1", "http://ledger.attacker.example:8765", {}),  # a rebound name
        ("127.0.0.1", "http://192.168.1.20:8765", {}),
        ("127.0.0.1", HERE, {"X-Forwarded-For": "203.0.113.9"}),  # something stands in front
        ("127.0.0.1", HERE, {"Forwarded": "for=203.0.113.9"}),
        ("127.0.0.1", HERE, {"Via": "1.1 proxy.example"}),
        ("127.0.0.1", HERE, {"CF-Connecting-IP": "203.0.113.9"}),
        ("127.0.0.1", HERE, {"True-Client-IP": "203.0.113.9"}),
        ("127.0.0.1", HERE, {"X-Forwarded-Proto": "https"}),
        ("127.0.0.1", HERE, {"X-Forwarded-Port": "443"}),
    ],
)
def test_only_a_call_from_this_pc_by_a_loopback_name_is_answered(stack, host, base_url, extra):
    client = stack.client(host, base_url)

    assert client.get(SETUP, headers=extra).json() == {"needed": False}
    assert _make(client, stack.password, headers={**COOKIE, **extra}).status_code == 404
    assert _accounts(stack) == []


@pytest.mark.parametrize(
    "base_url", ["http://localhost:8765", "http://127.0.0.1:9100", "http://[::1]:8765"]
)
def test_every_loopback_name_of_this_pc_is_accepted(stack, base_url):
    assert stack.client(base_url=base_url).get(SETUP).json() == {"needed": True}


def test_without_the_session_header_a_cross_site_form_cannot_make_the_owner(stack):
    got = _make(stack.client(), stack.password, headers={})

    assert got.status_code == 403 and got.json()["code"] == "cross_site_refused"
    assert _accounts(stack) == []


def test_another_origin_is_refused(stack):
    got = _make(
        stack.client(),
        stack.password,
        headers={**COOKIE, "Origin": "http://attacker.example"},
    )

    assert got.status_code == 403
    assert _accounts(stack) == []


def test_the_services_own_origin_is_accepted(stack):
    got = _make(stack.client(), stack.password, headers={**COOKIE, "Origin": HERE})

    assert got.status_code == 204


def test_the_embedded_apps_host_guard_stands_in_front(stack):
    app = create_embedded_app(stack.container, port=8765)
    client = TestClient(app, client=("127.0.0.1", 50000), base_url="http://attacker.example")

    assert client.get(SETUP).status_code == 400
    assert _make(client, stack.password).status_code == 400


@pytest.mark.parametrize(
    "body",
    [
        {"email": EMAIL, "password": "short-one"},
        {"email": "not-an-email", "password": "long-enough-password"},
        {"email": EMAIL, "password": "long-enough-password", "role": "viewer"},
        {"email": EMAIL},
    ],
)
def test_a_bad_body_is_refused_without_repeating_it(stack, body):
    got = stack.client().post(SETUP, json=body, headers=COOKIE)

    assert got.status_code == 422
    for value in body.values():
        assert value not in got.text
    assert _accounts(stack) == []


def test_the_body_is_capped_like_a_sign_in(stack):
    got = stack.client().post(
        SETUP, json={"email": EMAIL, "password": "x" * 5000}, headers=COOKIE
    )

    assert got.status_code == 413


def test_a_ledger_write_that_fails_leaves_no_account_so_setup_can_be_tried_again(
    stack, monkeypatch
):
    def broken(self, membership):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(SqlAlchemyMembershipRepository, "add", broken)
    client = stack.client()

    assert _make(client, stack.password).status_code == 500

    assert _accounts(stack) == []
    assert client.get(SETUP).json() == {"needed": True}


def test_another_sign_in_provider_has_no_setup_here(stack, monkeypatch):
    monkeypatch.setattr(stack.container.identity_provider(), "name", "supabase", raising=False)
    client = stack.client()

    assert client.get(SETUP).json() == {"needed": False}
    assert _make(client, stack.password).status_code == 409
    assert _accounts(stack) == []


def test_the_log_names_the_event_and_no_email_or_password(stack, caplog):
    client = stack.client()

    with caplog.at_level(logging.DEBUG):
        _make(client, stack.password)
        _make(client, stack.password)

    ours = [r.getMessage() for r in caplog.records if r.name.startswith("loan_manager")]
    assert "first_owner_created" in ours and "first_owner_refused" in ours
    assert not [line for line in ours if EMAIL in line or stack.password in line]


# ---- no one can sign in, and the screen cannot make an owner (review M3) ------------------------


def _run_the_account_command(stack, password: str) -> None:
    from loan_manager.infrastructure.auth import seed as account_command

    account_command.seed(
        stack.container.identity_provider(),
        stack.container.memberships(),
        lambda _prompt: password,
        out=lambda _line: None,
    )


def test_accounts_the_old_demo_left_get_the_account_command_and_keep_their_password(stack):
    """The demo used to save its accounts in the data folder, so the real ledger has accounts and
    no member: no one can sign in, and the set-up screen must not claim the ledger."""
    old, new = stack.password, secrets.token_urlsafe(16)
    stack.container.identity_provider().add_account("owner@finhive.local", old)
    client = stack.client()

    assert client.get(SETUP).json() == {"needed": False, "no_sign_in": True}
    assert _make(client, stack.password).status_code == 409
    assert _members(stack) == []

    _run_the_account_command(stack, new)

    assert client.get(SETUP).json() == {"needed": False}
    token = _token(client, "owner@finhive.local", old)  # not the newly typed one
    assert client.get("/api/me", headers=token).json()["role"] == "owner"


def test_members_whose_accounts_are_gone_get_the_account_command(stack):
    stack.container.memberships().add(Membership("gone", "org-old", "Old Org", Role.OWNER, True))
    client = stack.client()

    assert client.get(SETUP).json() == {"needed": False, "no_sign_in": True}

    _run_the_account_command(stack, stack.password)

    assert client.get(SETUP).json() == {"needed": False}
    token = _token(client, "owner@finhive.local", stack.password)
    assert client.get("/api/me", headers=token).json()["role"] == "owner"


def test_only_this_pc_is_told_that_no_one_can_sign_in(stack, monkeypatch):
    stack.container.memberships().add(Membership("gone", "org-old", "Old Org", Role.OWNER, True))

    assert stack.client("10.0.0.7").get(SETUP).json() == {"needed": False}
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    assert stack.client().get(SETUP).json() == {"needed": False}


# ---- item 4: the bookkeeper and the viewer ----------------------------------------------------


def _token(client: TestClient, email: str, password: str) -> dict[str, str]:
    got = client.post("/api/auth/token", json={"email": email, "password": password})
    return {"Authorization": f"Bearer {got.json()['access_token']}"}


def test_the_account_command_adds_the_other_two_and_no_second_owner(stack):
    """The Team tab cannot ADD a member: the account command does, then the owner resets their
    passwords in the web app. After a browser-made owner it must not ask for another owner."""
    from loan_manager.infrastructure.auth import seed as account_command

    client = stack.client()
    _make(client, stack.password)
    owner = _token(client, EMAIL, stack.password)
    before = client.get("/api/account/team", headers=owner).json()["members"]
    assert [m["role"] for m in before] == ["owner"]
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return stack.password

    account_command.seed(
        stack.container.identity_provider(), stack.container.memberships(), ask, out=lambda _l: None
    )

    assert not [p for p in asked if "owner@" in p]
    team = client.get("/api/account/team", headers=owner).json()["members"]
    assert sorted(m["role"] for m in team) == ["bookkeeper", "owner", "viewer"]
    viewer = next(m for m in team if m["role"] == "viewer")
    new = client.post(
        f"/api/account/team/{viewer['user_id']}/password",
        json={"current_password": stack.password, "kind": "words"},
        headers=owner,
    )
    assert new.status_code == 200
    assert _token(client, viewer["email"], new.json()["password"])


def test_the_account_command_refuses_while_finhive_is_open(stack, monkeypatch, capsys):
    """Review S1: it checks for an owner once, then waits at a password prompt. A browser-made
    owner in that gap gave the ledger two owners in two organisations."""
    from loan_manager.infrastructure import single_instance
    from loan_manager.infrastructure.auth import seed as account_command

    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return stack.password

    monkeypatch.setattr(account_command.getpass, "getpass", ask)
    running = single_instance.claim(config.DATA_DIR)  # the slot a running FinHive holds
    try:
        code = account_command.main([])
    finally:
        running.release()

    assert (code, asked, _accounts(stack), _members(stack)) == (1, [], [], [])
    assert "Close FinHive first" in capsys.readouterr().err

    assert account_command.main([]) == 0  # closed: the command runs and lets go of the slot
    single_instance.claim(config.DATA_DIR).release()
