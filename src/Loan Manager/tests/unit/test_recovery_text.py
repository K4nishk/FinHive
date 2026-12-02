"""Recovery instructions in main.py are platform-aware (Windows vs shell)."""
from __future__ import annotations

from pathlib import Path

import loan_manager.config as config
import loan_manager.infrastructure.database.session as db_session_module
import pytest
from loan_manager import main

from tests.unit.test_main_startup_gate import _key_env  # noqa: F401  (autouse key)
from tests.unit.test_report_proposal_migration import _pre_kch242_db, _ring

DB = Path("/data/loans.db")
APP = Path("/app/Loan Manager")


def test_recovery_commands_use_windows_wording_on_windows():
    backup, cd = main.recovery_commands(DB, APP, windows=True)

    assert backup.startswith("copy ")
    assert "%USERPROFILE%" in backup
    assert cd == f'cd /d "{APP}"'
    assert "cp " not in backup and "~/" not in backup


def test_recovery_commands_use_shell_wording_elsewhere():
    backup, cd = main.recovery_commands(DB, APP, windows=False)

    assert backup.startswith("cp ")
    assert "~/Desktop" in backup
    assert cd == f'cd "{APP}"'


def test_printed_migration_steps_say_cd_slash_d_on_windows(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "loans.db"
    _pre_kch242_db(db_path, _ring())
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(db_session_module, "DB_PATH", db_path)
    monkeypatch.setattr(main, "_on_windows", lambda: True)

    with pytest.raises(SystemExit):
        main.main()

    app_dir = Path(main.__file__).resolve().parent.parent
    assert f'cd /d "{app_dir}"' in capsys.readouterr().err
