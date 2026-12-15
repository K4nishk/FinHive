"""Lane W-ACCT: the Account settings routes for the encryption key (Q139 to Q149).

- GET  /api/account/key          owner: where the key lives, its version, rotation dates, banner
- POST /api/account/key/rotate   owner: "Rotate now" (backup first; every web session ends)
- POST /api/account/key/backup   owner: an encrypted key backup and its passphrase, shown once

Through the real Container, the real local provider and a throwaway ledger and key file.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import textwrap
from datetime import date, timedelta

import pytest
from loan_manager import config
from loan_manager.infrastructure.auth import passphrase
from loan_manager.infrastructure.database.models import LoanModel
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.security import key_backup, key_provider

from tests.api import test_api_account_passwords as _passwords
from tests.api.test_api_account_passwords import BOOKKEEPER, OWNER, VIEWER, _auth, _token
from tests.unit.infrastructure.test_key_rotation import _write_rows

stack = _passwords.stack  # the same throwaway stack as the password routes


@pytest.fixture(autouse=True)
def _no_key_in_the_environment(monkeypatch):
    for name in ("FINHIVE_KEY_VERSION", "FINHIVE_MASTER_KEY_V1", "FINHIVE_MASTER_KEY_V2"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def owner(stack):
    stack.container.get_key_ring()  # makes the throwaway key file
    _write_rows(DatabaseSession.get_engine())
    return _auth(_token(stack, OWNER))


def _export(stack, headers):
    return stack.client().post("/api/account/key/backup", headers=headers)


def _status(stack, headers):
    got = stack.client().get("/api/account/key", headers=headers)
    assert got.status_code == 200, got.text
    return got.json()


def test_the_owner_reads_where_the_key_lives_and_when_it_is_due(stack, owner):
    body = _status(stack, owner)
    assert body == {
        "source": "file",
        "version": 1,
        "rotated_on": None,
        "due_on": (date.today() + timedelta(days=90)).isoformat(),
        "banner": None,
        "backup_exported_on": None,
        "backup_due": False,
    }


def test_after_rotate_now_only_the_saved_confirmation_clears_the_fresh_backup_ask(stack, owner):
    """Q149, Q183 (review N4): the banner flag is up after a rotation. The download alone leaves
    it up (the owner may never have seen the words); "I wrote down the 6 words" clears it."""
    assert stack.client().post("/api/account/key/rotate", headers=owner).status_code == 200
    again = _auth(_token(stack, OWNER))  # the rotation ended every web session
    assert _status(stack, again)["backup_due"] is True
    assert _export(stack, again).status_code == 200
    assert _status(stack, again)["backup_due"] is True
    saved = stack.client().post("/api/account/key/backup/saved", headers=again)
    assert saved.status_code == 204
    assert saved.content == b""
    assert _status(stack, again)["backup_due"] is False


@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/account/key"), ("POST", "/api/account/key/rotate"),
     ("POST", "/api/account/key/backup"), ("POST", "/api/account/key/backup/saved")],
)
def test_only_the_owner_sees_or_changes_the_key(stack, owner, email, method, path):
    before = config.KEY_FILE.read_bytes()
    got = stack.client().request(method, path, headers=_auth(_token(stack, email)))
    assert got.status_code == 403
    assert config.KEY_FILE.read_bytes() == before


def test_rotate_now_backs_up_re_encrypts_and_ends_every_web_session(stack, owner):
    keeper = _auth(_token(stack, BOOKKEEPER))
    got = stack.client().post("/api/account/key/rotate", headers=owner)
    assert got.status_code == 200, got.text
    assert got.json() == {"version": 2, "rotated_on": date.today().isoformat()}
    assert list(config.BACKUP_DIR.glob("before-key-rotation-*.db"))
    ring = key_provider.read_key_file_vars(config.KEY_FILE)
    assert ring["FINHIVE_KEY_VERSION"] == "2" and "FINHIVE_MASTER_KEY_V1" in ring
    for headers in (owner, keeper):  # the sign-in key rotated with it
        assert stack.client().get("/api/account", headers=headers).status_code == 401
    again = _auth(_token(stack, OWNER))
    body = _status(stack, again)
    assert (body["version"], body["rotated_on"], body["banner"]) == (
        2, date.today().isoformat(), None,
    )
    session = DatabaseSession.get_session()
    try:
        loan = session.query(LoanModel).one()
        assert (loan.borrower_name, loan.amount, loan.key_version) == ("asha rao", 150000, 2)
    finally:
        session.close()


def test_a_failed_re_encryption_after_the_key_moved_says_restart_not_not_rotated(
    stack, owner, monkeypatch
):
    """Review N2 (probe P2): the key file is already at v2 when the re-encryption fails, so the
    answer says the new key is in place and a restart finishes the job (trying again would only
    add v3). No exception text in the body."""
    from loan_manager.infrastructure.security import key_rotation

    def boom(engine, ring):
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(key_rotation, "reencrypt", boom)
    got = stack.client().post("/api/account/key/rotate", headers=owner)
    assert got.status_code == 503, got.text
    assert got.json()["code"] == "reencrypt_pending"
    assert got.json()["title"] == (
        "The new key is in place; restart FinHive to finish moving the ledger to it."
    )
    assert "disk I/O error" not in got.text
    assert key_provider.read_key_file_vars(config.KEY_FILE)["FINHIVE_KEY_VERSION"] == "2"


def test_a_failed_backup_answers_503_and_changes_nothing(stack, owner, monkeypatch):
    before = config.KEY_FILE.read_bytes()

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(stack.container.backup_service, "create_backup", broken)
    got = stack.client().post("/api/account/key/rotate", headers=owner)
    assert got.status_code == 503
    assert got.json()["code"] == "backup_failed"
    assert "disk full" not in got.text
    assert config.KEY_FILE.read_bytes() == before
    assert stack.client().get("/api/account", headers=owner).status_code == 200


def test_a_key_from_the_environment_is_shown_and_never_rotated_or_exported(
    stack, owner, monkeypatch
):
    for name, value in key_provider.read_key_file_vars(config.KEY_FILE).items():
        monkeypatch.setenv(name, value)
    before = config.KEY_FILE.read_bytes()
    body = _status(stack, owner)
    assert (body["source"], body["banner"], body["due_on"]) == ("environment", "environment", None)
    for path in ("/api/account/key/rotate", "/api/account/key/backup"):
        got = stack.client().post(path, headers=owner)
        assert got.status_code == 409
        assert got.json()["code"] == "key_from_environment"
    assert config.KEY_FILE.read_bytes() == before


def test_rotation_refuses_while_another_finhive_holds_a_slot(stack, owner, monkeypatch):
    from loan_manager.infrastructure import single_instance

    class Slot:
        def others_alive(self):
            return True

    monkeypatch.setattr(single_instance, "process_slot", lambda: Slot())
    got = stack.client().post("/api/account/key/rotate", headers=owner)
    assert got.status_code == 409
    assert got.json()["code"] == "another_finhive_open"


def _holder(data_dir):
    """A second FinHive (the desktop stand-in): a child process holding a real slot."""
    code = textwrap.dedent(f"""
        import sys
        from loan_manager.infrastructure import single_instance
        slot = single_instance.claim({str(data_dir)!r})
        print("held", flush=True)
        sys.stdin.readline()
    """)
    child = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    assert child.stdout.readline().strip() == "held"
    return child


def test_a_process_with_no_slot_refuses_rotation_while_another_finhive_is_open(stack, owner):
    """Review N1 (probe P1): a process that holds no slot cannot see another FinHive, so it
    fails closed: Rotate now is 409 and the key file is untouched."""
    from loan_manager.infrastructure import single_instance

    single_instance.release_for_process()  # this process holds no slot
    holder = _holder(config.DATA_DIR)
    try:
        with pytest.raises(single_instance.AlreadyOpenError):
            single_instance.claim(config.DATA_DIR)  # another FinHive IS open
        assert single_instance.process_slot() is None
        before = config.KEY_FILE.read_bytes()
        got = stack.client().post("/api/account/key/rotate", headers=owner)
        assert got.status_code == 409, got.text
        assert got.json()["code"] == "another_finhive_open"
        assert config.KEY_FILE.read_bytes() == before
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(10)


def test_the_key_backup_is_answered_once_and_opens_with_its_passphrase(stack, owner, caplog):
    caplog.set_level(logging.DEBUG)
    got = stack.client().post("/api/account/key/backup", headers=owner)
    assert got.status_code == 200, got.text
    body = got.json()
    assert set(body) == {"filename", "passphrase", "file_text"}
    assert body["filename"] == f"finhive-key-backup-{date.today().isoformat()}.json"
    assert len(body["passphrase"].split(passphrase.SEPARATOR)) == passphrase.BACKUP_WORDS
    values = key_backup.open_backup(body["file_text"], body["passphrase"])
    assert values == key_provider.read_key_file_vars(config.KEY_FILE)
    assert got.headers["cache-control"] == "no-store"
    assert _status(stack, owner)["backup_exported_on"] == date.today().isoformat()
    logged = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "key backup exported by user 1" in logged
    assert body["passphrase"] not in logged
    for value in values.values():
        if len(value) > 4:
            assert value not in logged
