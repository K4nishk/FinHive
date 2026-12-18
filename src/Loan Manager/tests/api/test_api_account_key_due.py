"""Lane KEYDUE item 2 (Q199): the hosted key's due date, countdown and banner on the Account route.

`GET /api/account/key` on a hosted server ledger answers the rotation date from the ledger, a year
of days, `days_left` and the banner stage (`due_30`, `due_7`, `due_2`, `overdue`). Only the owner
reads it. The desktop's answer is untouched (`test_api_account_key.py` pins its exact body).

Through the real Container, the real local provider and a throwaway ledger. The Postgres tests
run when `FINHIVE_TEST_POSTGRES_URL` is set; the hosted demo's SQLite ledger keeps the old
`.env` banner.
"""

from __future__ import annotations

import base64
from datetime import date, timedelta

import pytest
from loan_manager import config
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.security import hosted_key_state as hks
from sqlalchemy import update

from tests import postgres_support as pg
from tests.api import test_api_account_passwords as _passwords
from tests.api.test_api_account_passwords import BOOKKEEPER, OWNER, VIEWER, _auth, _token

stack = _passwords.stack
KEY = base64.b64encode(b"\x72" * 32).decode()
TODAY = date.today()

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
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", KEY)


def _rotated(days_ago: int) -> None:
    with DatabaseSession.get_engine().begin() as conn:
        conn.execute(update(hks._T).values(rotated_on=TODAY - timedelta(days=days_ago)))


@pytest.fixture
def started(hosted, stack):
    """A hosted Postgres ledger at the head whose first hosted start has run."""
    stack.container.get_key_ring()
    stack.container.upgrade_ledger()
    stack.container.start_hosted_key_state()
    return stack


def _status(stack, token: str) -> dict:
    got = stack.client().get("/api/account/key", headers=_auth(token))
    assert got.status_code == 200, got.text
    return got.json()


@needs_postgres
def test_a_new_hosted_ledger_is_due_in_a_year_with_no_banner(started):
    body = _status(started, _token(started, OWNER))
    assert body.get("hosted") is True and body["source"] == "environment"
    assert body["rotated_on"] == TODAY.isoformat()
    assert body["due_on"] == (TODAY + timedelta(days=365)).isoformat()
    assert (body.get("days_left"), body["banner"]) == (365, None)


@needs_postgres
@pytest.mark.parametrize(
    ("days_ago", "banner", "left"),
    [
        (334, None, 31),
        (335, "due_30", 30),
        (358, "due_7", 7),
        (363, "due_2", 2),
        (365, "due_2", 0),
        (366, "overdue", -1),
    ],
)
def test_the_banner_and_the_countdown_for_each_stage(started, days_ago, banner, left):
    _rotated(days_ago)
    body = _status(started, _token(started, OWNER))
    assert (body.get("banner"), body.get("days_left")) == (banner, left)
    assert body["due_on"] == (TODAY - timedelta(days=days_ago - 365)).isoformat()


@needs_postgres
@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
def test_only_the_owner_reads_the_hosted_key_status(started, email):
    _rotated(363)
    got = started.client().get("/api/account/key", headers=_auth(_token(started, email)))
    assert got.status_code == 403
    assert "due_2" not in got.text and "days_left" not in got.text


@pytest.mark.sqlite_only("the hosted demo's ledger is a SQLite file: no key date table")
def test_a_hosted_sqlite_ledger_keeps_the_dot_env_banner_and_no_countdown(hosted, stack):
    stack.container.get_key_ring()
    body = _status(stack, _token(stack, OWNER))
    assert body["banner"] == "environment" and body["due_on"] is None
    assert "hosted" not in body and "days_left" not in body  # the desktop's bytes, unchanged
