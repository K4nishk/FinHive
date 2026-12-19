"""Lane KEYDUE item 3 (Q199): the owner's list of reminder addresses.

- GET /api/account/key/reminders   owner: the list, how many it may hold, whether mail is set up
- PUT /api/account/key/reminders   owner: replace the list (at most 5, each a plain address)

Hosted server ledgers only. The addresses are personal data: they are encrypted in the ledger,
they travel in bodies only, and no log line, error body or audit entry carries one (rule 9).
Through the real Container, the real local provider and a throwaway ledger (the Postgres tests
run when `FINHIVE_TEST_POSTGRES_URL` is set).
"""

from __future__ import annotations

import base64
import logging

import pytest
from loan_manager import config
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.security import hosted_key_state as hks
from sqlalchemy import text

from tests import postgres_support as pg
from tests.api import test_api_account_passwords as _passwords
from tests.api.test_api_account_passwords import BOOKKEEPER, OWNER, VIEWER, _auth, _token

stack = _passwords.stack
KEY = base64.b64encode(b"\x73" * 32).decode()
URL = "/api/account/key/reminders"
A1, A2 = "owner@example.org", "Client.Finance@Example.org"
A2_CLEAN = "client.finance@example.org"

needs_postgres = pytest.mark.skipif(
    pg.server_url_for_tests() is None,
    reason="needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)",
)


@pytest.fixture
def hosted(monkeypatch):
    """The hosted settings and the key in the environment. Request it BEFORE `stack`."""
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
    monkeypatch.setenv(config.PROXY_KEY_ENV, "k" * 20)
    monkeypatch.delenv(config.GO_LIVE_ENV, raising=False)
    monkeypatch.delenv(config.SMTP_FROM_ENV, raising=False)
    monkeypatch.delenv(config.SMTP_PASSWORD_ENV, raising=False)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", KEY)


@pytest.fixture
def started(hosted, stack):
    stack.container.get_key_ring()
    stack.container.upgrade_ledger()
    stack.container.start_hosted_key_state()
    return stack


def _put(stack, token: str, addresses):
    return stack.client().put(URL, headers=_auth(token), json={"addresses": addresses})


def _get(stack, token: str):
    return stack.client().get(URL, headers=_auth(token))


@needs_postgres
def test_the_owner_starts_with_an_empty_list_that_holds_five(started):
    got = _get(started, _token(started, OWNER))
    assert got.status_code == 200, got.text
    assert got.json() == {
        "addresses": [],
        "max_addresses": 5,
        "available": True,
        "email_configured": False,
        "waiting": [],
        "confirmation_mail": "none",
        "code_valid_hours": 24,
    }


@needs_postgres
def test_the_owner_adds_addresses_and_lists_them_lower_case_without_duplicates(started):
    token = _token(started, OWNER)
    put = _put(started, token, [A1, A2, A1.upper()])
    assert put.status_code == 200, put.text
    assert put.json()["addresses"] == [A1, A2_CLEAN]
    assert _get(started, token).json()["addresses"] == [A1, A2_CLEAN]


@needs_postgres
def test_the_owner_removes_an_address_and_clears_the_list(started):
    token = _token(started, OWNER)
    _put(started, token, [A1, A2])
    assert _put(started, token, [A1]).json()["addresses"] == [A1]
    assert _put(started, token, []).json()["addresses"] == []
    assert _get(started, token).json()["addresses"] == []


@needs_postgres
def test_the_list_is_encrypted_in_the_ledger(started):
    _put(started, _token(started, OWNER), [A1, A2])
    with DatabaseSession.get_engine().connect() as conn:
        raw = conn.execute(text("SELECT reminder_addresses_ct FROM hosted_key_state")).scalar()
    assert isinstance(raw, bytes)
    assert b"example.org" not in raw and b"owner" not in raw


@needs_postgres
@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
def test_the_other_roles_cannot_read_or_change_the_list(started, email):
    _put(started, _token(started, OWNER), [A1])
    token = _token(started, email)
    assert _get(started, token).status_code == 403
    refused = _put(started, token, ["someone@example.org"])
    assert refused.status_code == 403
    assert A1 not in refused.text and "someone" not in refused.text
    assert _get(started, _token(started, OWNER)).json()["addresses"] == [A1]  # unchanged


@needs_postgres
def test_a_sixth_address_is_refused_and_the_list_stays(started):
    token = _token(started, OWNER)
    _put(started, token, [A1])
    six = [f"person{n}@example.org" for n in range(6)]
    got = _put(started, token, six)
    assert got.status_code == 400
    assert got.json()["code"] == "too_many_addresses"
    assert "person0" not in got.text
    assert _get(started, token).json()["addresses"] == [A1]
    assert _put(started, token, six[:5]).status_code == 200  # five is fine


@needs_postgres
@pytest.mark.parametrize(
    "bad",
    ["not-an-address", "a@b", "two words@example.org", "a@example.org, b@example.org",
     "a@example.org\r\nBcc: x@example.org", "<a@example.org>", ""],
)
def test_a_bad_address_is_refused_without_echoing_it(started, bad):
    token = _token(started, OWNER)
    _put(started, token, [A1])
    got = _put(started, token, [A2, bad])
    assert got.status_code == 400
    assert got.json()["code"] == "invalid_address"
    for echoed in ("Bcc", "two words", "not-an-address"):
        assert echoed not in got.text
    assert _get(started, token).json()["addresses"] == [A1]  # nothing partly saved


@needs_postgres
def test_a_malformed_body_is_422_and_never_echoed(started):
    token = _token(started, OWNER)
    for body in ({"addresses": "owner@example.org"}, {"addresses": [A1], "extra": 1}, {}):
        got = started.client().put(URL, headers=_auth(token), json=body)
        assert got.status_code == 422
        assert "example.org" not in got.text


@needs_postgres
def test_no_log_line_carries_an_address_and_the_audit_line_names_the_user_number(
    started, caplog
):
    token = _token(started, OWNER)
    with caplog.at_level(logging.DEBUG):
        _put(started, token, [A1, A2])
        _put(started, token, ["bad address"])
        _get(started, token)
        _put(started, _token(started, VIEWER), ["viewer-try@example.org"])
    assert "example.org" not in caplog.text and "Example.org" not in caplog.text
    assert "key reminder addresses changed by user 1 (2 addresses)" in caplog.text


@needs_postgres
def test_the_status_says_when_mail_is_set_up_and_never_what_it_is_set_to(started, monkeypatch):
    monkeypatch.setenv(config.SMTP_FROM_ENV, "finhive.sender@gmail.com")
    monkeypatch.setenv(config.SMTP_PASSWORD_ENV, "abcd efgh ijkl mnop")
    got = _get(started, _token(started, OWNER))
    assert got.json()["email_configured"] is True
    assert "finhive.sender" not in got.text and "abcd" not in got.text


def test_a_signed_out_caller_gets_401(hosted, stack):
    assert stack.client().get(URL).status_code == 401
    assert stack.client().put(URL, json={"addresses": []}).status_code == 401


def test_a_ledger_that_is_not_hosted_has_no_list_and_refuses_one(stack):
    token = _token(stack, OWNER)  # no hosted settings: the desktop's own ledger
    got = _get(stack, token)
    assert got.status_code == 200
    assert got.json() == {
        "addresses": [],
        "max_addresses": 5,
        "available": False,
        "email_configured": False,
        "waiting": [],
        "confirmation_mail": "none",
        "code_valid_hours": 24,
    }
    put = _put(stack, token, [A1])
    assert put.status_code == 409 and put.json()["code"] == "not_hosted"


def test_the_list_cannot_exceed_what_the_state_module_allows():
    assert hks.MAX_ADDRESSES == 5
