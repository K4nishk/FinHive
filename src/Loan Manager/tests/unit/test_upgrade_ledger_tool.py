"""The upgrade command asks for the A6 backup on a server database (STACK-FIX item 6, H-Q32).

A server database has no file to copy, so without `--backup-confirmed` the command refuses before
it opens anything. A SQLite ledger keeps its file backup and needs no flag. The run on Postgres
itself is in tests/integration/test_hosted_on_postgres.py.
"""

from __future__ import annotations

import pytest
from loan_manager import config
from loan_manager.infrastructure.alembic_migrations import pending_upgrade
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.tools import upgrade_ledger

UNREACHABLE = "postgresql://leaky_user:leaky_pw@127.0.0.1:47111/leaky_db?connect_timeout=2"


def test_a_server_database_without_the_flag_is_refused_before_it_is_opened(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv(config.DATABASE_URL_ENV, UNREACHABLE)
    opened: list[int] = []
    monkeypatch.setattr(
        DatabaseSession, "initialize", classmethod(lambda cls, p=None: opened.append(1))
    )
    assert upgrade_ledger.main([]) == 1
    err = capsys.readouterr().err
    assert "A6" in err and "--backup-confirmed" in err
    assert opened == []  # not even the create_all of initialize ran
    for secret in ("leaky_user", "leaky_pw", "leaky_db", "127.0.0.1"):
        assert secret not in err


def test_a_server_database_with_the_flag_goes_on_to_open_it(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv(config.DATABASE_URL_ENV, UNREACHABLE)
    assert upgrade_ledger.main(["--backup-confirmed"]) == 1  # nobody listens: the plain sentence
    err = capsys.readouterr().err
    assert "A6" not in err and "could not be opened" in err
    for secret in ("leaky_user", "leaky_pw", "leaky_db", "127.0.0.1"):
        assert secret not in err


def test_a_sqlite_ledger_needs_no_flag_and_keeps_its_file_backup(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.delenv(config.DATABASE_URL_ENV, raising=False)
    assert upgrade_ledger.main([]) == 0
    assert "at head" in capsys.readouterr().out
    assert pending_upgrade(DatabaseSession.get_engine()) is None
    assert list(config.BACKUP_DIR.glob("pre-migration-*"))  # the copy taken before the upgrade


def test_help_says_the_backup_flag_is_the_owners_word_and_is_not_checked(capsys) -> None:
    """C2 review N2: nothing ties `--backup-confirmed` to a backup that ran."""
    with pytest.raises(SystemExit):
        upgrade_ledger.main(["--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "your word" in text and "nothing checks" in text
