"""The owner's security record (Q246) and the AI service's key in the ledger (Q247)."""

from __future__ import annotations

import pytest
from finhive_app import config
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.security import security_log

from tests.api import test_api_account_passwords as _passwords
from tests.api.test_api_account_passwords import BOOKKEEPER, OWNER, VIEWER, _auth, _token

stack = _passwords.stack
KEY = "sk-or-made-up-0123456789"
NAME = "OPENROUTER_API_KEY"


@pytest.fixture(autouse=True)
def _no_ai_key(monkeypatch):
    monkeypatch.delenv(NAME, raising=False)


def _activity(stack, token):
    got = stack.client().get("/api/security/activity", headers=_auth(token))
    assert got.status_code == 200, got.text
    return got.json()


def _fail(stack, email):
    wrong = {"email": email, "password": "not-the-password"}
    assert stack.client().post("/api/auth/token", json=wrong).status_code == 401


def test_the_record_says_what_was_done_and_by_whom(stack):
    _token(stack, OWNER)
    _fail(stack, VIEWER)
    _fail(stack, "nobody@example.test")
    helper = _token(stack, BOOKKEEPER)
    client = stack.client()
    assert client.get("/api/securities/export", headers=_auth(helper)).status_code == 200
    owner = _token(stack, OWNER)
    client.get("/api/deposits/export", headers=_auth(owner))

    said = _activity(stack, owner)

    assert [(i["action"], i["user_number"], i["by_you"]) for i in said["items"]] == [
        ("deposits_exported", 1, True),
        ("signed_in", 1, True),
        ("securities_exported", 2, False),
        ("signed_in", 2, False),
        ("sign_in_failed", None, False),
        ("sign_in_failed", 3, False),
        ("signed_in", 1, True),
    ]
    assert said["since"] is not None
    assert said["to_check"] == 3  # two failures and somebody else's export


def test_a_first_sign_in_has_nothing_to_check(stack):
    said = _activity(stack, _token(stack, OWNER))
    assert (said["since"], said["to_check"]) == (None, 0)


def test_a_locked_out_sign_in_is_recorded(stack):
    client, owner = stack.client(), _token(stack, OWNER)
    wrong = {"email": VIEWER, "password": "not-the-password"}
    codes = [client.post("/api/auth/token", json=wrong).status_code for _ in range(6)]
    assert codes[-1] == 429
    actions = [i["action"] for i in _activity(stack, owner)["items"]]
    assert "sign_in_blocked" in actions


@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
def test_only_the_owner_reads_the_record_or_touches_the_key(stack, email):
    who, client = _auth(_token(stack, email)), stack.client()
    assert client.get("/api/security/activity", headers=who).status_code == 403
    assert client.get("/api/security/ask-key", headers=who).status_code == 403
    put = client.put("/api/security/ask-key", headers=who, json={"api_key": KEY})
    assert put.status_code == 403
    assert client.delete("/api/security/ask-key", headers=who).status_code == 403


def test_the_record_keeps_its_newest_entries(stack, monkeypatch):
    monkeypatch.setattr(security_log, "KEPT", 3)
    log = stack.container.security_log()
    for _ in range(5):
        log.record(security_log.PAN_SHOWN, None)
    assert len(log.read("x").events) == 3


def test_a_record_that_fails_does_not_stop_a_sign_in(stack, monkeypatch):
    def broken(*_):
        raise RuntimeError("no")

    monkeypatch.setattr(security_log.SecurityLog, "record", broken)
    _token(stack, OWNER)


# ---- the AI service's key ----------------------------------------------------------------------


def _stored() -> tuple[bytes, int]:
    """The row as the database holds it, on SQLite or Postgres."""
    with DatabaseSession.get_engine().connect() as c:
        row = c.exec_driver_sql("SELECT value_ct, key_version FROM app_secrets").one()
    return bytes(row[0]), row[1]


def _status(stack, owner):
    return stack.client().get("/api/security/ask-key", headers=_auth(owner)).json()


def test_a_saved_key_is_encrypted_used_and_never_shown(stack, caplog):
    owner, client = _token(stack, OWNER), stack.client()
    assert _status(stack, owner) == {"kept_in": None, "in_env_file": False}

    put = client.put("/api/security/ask-key", headers=_auth(owner), json={"api_key": f" {KEY} "})

    assert put.status_code == 204
    assert _status(stack, owner) == {"kept_in": "finhive", "in_env_file": False}
    assert stack.container._ask_environ().get(NAME) == KEY
    assert KEY.encode() not in _stored()[0]
    assert KEY not in caplog.text
    assert _activity(stack, owner)["items"][0]["action"] == "ask_key_changed"

    assert client.delete("/api/security/ask-key", headers=_auth(owner)).status_code == 204
    assert _status(stack, owner)["kept_in"] is None
    assert stack.container._ask_environ().get(NAME) is None


def test_the_saved_key_wins_over_the_env_file_and_the_owner_is_told(stack, monkeypatch):
    monkeypatch.setenv(NAME, "from-the-env-file-0000")
    owner = _token(stack, OWNER)
    assert _status(stack, owner) == {"kept_in": "env_file", "in_env_file": True}
    assert stack.container._ask_environ().get(NAME) == "from-the-env-file-0000"

    stack.container.app_secrets().put(NAME, KEY)

    assert _status(stack, owner) == {"kept_in": "finhive", "in_env_file": True}
    assert stack.container._ask_environ().get(NAME) == KEY


@pytest.mark.sqlite_only("a key rotation first copies the ledger file")
def test_the_saved_key_survives_a_key_rotation(stack):
    stack.container.get_key_ring()  # makes the throwaway key file
    stack.container.app_secrets().put(NAME, KEY)
    before = _stored()

    assert stack.container.rotate_key() == 2

    after = _stored()
    assert after[1] == 2 and after[0] != before[0]
    assert stack.container.app_secrets().get(NAME) == KEY


@pytest.mark.parametrize("bad", ["", "0123456789", "has a space in the middle", "ключ" * 10, "x" * 301])
def test_a_text_that_is_no_key_is_refused_and_not_repeated(stack, bad):
    got = stack.client().put(
        "/api/security/ask-key", headers=_auth(_token(stack, OWNER)), json={"api_key": bad}
    )
    assert got.status_code == 422
    assert not bad or bad not in got.text


def test_a_hosted_service_keeps_its_own_key(stack, monkeypatch):
    owner = _auth(_token(stack, OWNER))
    monkeypatch.setattr(config, "hosted_mode", lambda env=None: True)
    for method, body in (("GET", None), ("PUT", {"api_key": KEY}), ("DELETE", None)):
        got = stack.client().request(method, "/api/security/ask-key", headers=owner, json=body)
        assert (got.status_code, got.json()["code"]) == (409, "kept_by_the_server")
