"""Lane KEYROT item 3 (H-Q31): "Rotate now" on a hosted or server ledger.

The desktop rotation works on a key FILE and the ledger FILE. A hosted service takes its keys from
the environment and its ledger is a Postgres database, so Account settings cannot rotate it: the
owner does it with the rotation job (`docs/security/key-rotation.md`, "A hosted ledger"). The route
answers one plain refusal that names that page. It makes no backup, no key file, no half rotation.

Through the real Container, the real local provider and a throwaway ledger (Postgres when
`FINHIVE_TEST_POSTGRES_URL` is set, else SQLite: the hosted demo's ledger is a file).
"""

from __future__ import annotations

import base64

import pytest
from loan_manager import config
from loan_manager.infrastructure.database.session import DatabaseSession

from tests import postgres_support as pg
from tests.api import test_api_account_passwords as _passwords
from tests.api.test_api_account_passwords import OWNER, _auth, _token
from tests.unit.infrastructure.test_key_rotation import _write_rows

stack = _passwords.stack
KEY = base64.b64encode(b"\x71" * 32).decode()
RUNBOOK = "docs/security/key-rotation.md"


@pytest.fixture
def hosted(monkeypatch):
    """The hosted settings and the key in the environment, as Cloud Run gives them. Request it
    BEFORE `stack`: the app reads hosted mode when it is built."""
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
    monkeypatch.setenv(config.PROXY_KEY_ENV, "k" * 20)
    monkeypatch.delenv(config.GO_LIVE_ENV, raising=False)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", KEY)


ENCRYPTED_TABLES = ("securities", "security_history", "reports", "report_records", "agent_turns")


def _rows_of_the_ledger(engine) -> list:
    return pg.ledger_rows(engine, ENCRYPTED_TABLES)


def test_rotate_now_in_hosted_mode_refuses_plainly_and_names_the_runbook(hosted, stack):
    stack.container.get_key_ring()
    engine = DatabaseSession.get_engine()
    _write_rows(engine)
    owner = _auth(_token(stack, OWNER))
    before = _rows_of_the_ledger(engine)

    got = stack.client().post("/api/account/key/rotate", headers=owner)

    assert got.status_code == 409, got.text
    body = got.json()
    assert body["code"] == "server_ledger"
    assert RUNBOOK in body["title"] and "rotation job" in body["title"]
    assert _rows_of_the_ledger(engine) == before  # no row moved
    assert not config.KEY_FILE.exists()  # no key file was made on the container's disk
    assert not list(config.BACKUP_DIR.glob("before-key-rotation-*"))  # and no backup attempted
    # the sign-in session is still good: nothing rotated
    assert stack.client().get("/api/account", headers=owner).status_code == 200
