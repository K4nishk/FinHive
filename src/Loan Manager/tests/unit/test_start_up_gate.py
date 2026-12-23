"""The start-up gate on an old ledger (KCH-227, KCH-242): refuse and say what to do.

A ledger that predates encryption or report proposals must not be opened, and must NEVER be
migrated by the start itself: it rewrites the owner's only copy of the loan book, one way. The
owner is told the exact commands. Moved from the desktop's start-up tests when the desktop was
removed (Q208): the web service's start is now the only one a person sees.

Every path here is redirected to `tmp_path` by the autouse `_redirect_data_paths` fixture in
`tests/conftest.py`; these tests point `DB_PATH` at a database they build and own.
"""

from __future__ import annotations

import base64
import logging
import sys
from pathlib import Path

import loan_manager
import loan_manager.config as config
import loan_manager.infrastructure.database.session as db_session_module
import pytest
from fastapi import FastAPI
from loan_manager import housekeeping
from loan_manager.api import lifecycle

from tests.sqlite_support import committed_connection
from tests.unit.test_report_proposal_migration import M1, _pre_kch242_db, _ring

APP_DIR = Path(loan_manager.__file__).resolve().parent.parent
PROPOSALS = "loan_manager.infrastructure.migrations.add_report_proposal_columns"
ENCRYPTION = "loan_manager.infrastructure.migrations.encrypt_existing_rows"


@pytest.fixture(autouse=True)
def _key_env(monkeypatch):
    """The start proves the key can decrypt a stored row (F-006 review #3), so this must be the
    key the rows were written under: `_ring()`'s master `M1`."""
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(M1).decode())


def _point_db_at(monkeypatch, path) -> None:
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(db_session_module, "DB_PATH", path)


def _old_ledger(tmp_path, monkeypatch) -> Path:
    db_path = tmp_path / "loans.db"
    _pre_kch242_db(db_path, _ring())  # post-KCH-227, pre-KCH-242
    _point_db_at(monkeypatch, db_path)
    return db_path


def _expected_cd() -> str:
    # Built here, not taken from the code, so a wrong folder fails. cmd.exe needs `cd /d`.
    return f'cd /d "{APP_DIR}"' if sys.platform == "win32" else f'cd "{APP_DIR}"'


def test_a_ledger_before_report_proposals_is_refused_with_the_command_and_left_alone(
    tmp_path, monkeypatch, caplog
):
    db_path = _old_ledger(tmp_path, monkeypatch)

    with caplog.at_level(logging.DEBUG), pytest.raises(lifecycle.StartupError) as refused:
        lifecycle.start_runtime(FastAPI())

    said = str(refused.value)
    assert said.startswith("the ledger predates report proposals")
    assert f'"{sys.executable}" -m {PROPOSALS} --db "{db_path}"' in said
    assert _expected_cd() in said
    assert "backup" in said.lower()
    # The migration never ran: the old shape is still there, and it made no backup of its own.
    with committed_connection(db_path) as conn:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(reports)")}
    assert "actor" not in columns
    assert not (tmp_path / "loans.db.pre-kch242-backup").exists()
    assert not any(PROPOSALS in record.getMessage() for record in caplog.records)


def test_a_migrated_ledger_passes_the_gate(tmp_path, monkeypatch):
    from loan_manager.infrastructure.migrations.add_report_proposal_columns import migrate

    db_path = _old_ledger(tmp_path, monkeypatch)
    migrate(db_path, _ring())

    container = lifecycle.start_runtime(FastAPI())
    container.shutdown()


def test_a_ledger_before_encryption_is_refused_with_the_four_steps(tmp_path, monkeypatch):
    db_path = _old_ledger(tmp_path, monkeypatch)
    monkeypatch.setattr(f"{ENCRYPTION}.needs_migration", lambda path: True)

    with pytest.raises(lifecycle.StartupError) as refused:
        lifecycle.start_runtime(FastAPI())

    said = str(refused.value)
    assert said.startswith("the ledger predates encryption at rest")
    backup, cd = housekeeping.recovery_commands(db_path, APP_DIR)
    for needed in (
        "STEP 1", backup, "STEP 2", str(config.KEY_FILE), "STEP 3", cd,
        f'"{sys.executable}" -m {ENCRYPTION}', "STEP 4",
    ):
        assert needed in said, needed


DB = Path("/data/loans.db")
APP = Path("/app/Loan Manager")


def test_recovery_commands_use_windows_wording_on_windows():
    backup, cd = housekeeping.recovery_commands(DB, APP, windows=True)

    assert backup.startswith("copy ")
    assert "%USERPROFILE%" in backup
    assert cd == f'cd /d "{APP}"'
    assert "cp " not in backup and "~/" not in backup


def test_recovery_commands_use_shell_wording_elsewhere():
    backup, cd = housekeeping.recovery_commands(DB, APP, windows=False)

    assert backup.startswith("cp ")
    assert "~/Desktop" in backup
    assert cd == f'cd "{APP}"'


def test_the_printed_steps_say_cd_slash_d_on_windows(tmp_path, monkeypatch):
    _old_ledger(tmp_path, monkeypatch)
    monkeypatch.setattr(housekeeping, "_on_windows", lambda: True)

    with pytest.raises(lifecycle.StartupError) as refused:
        lifecycle.start_runtime(FastAPI())

    assert f'cd /d "{APP_DIR}"' in str(refused.value)
