"""Review N1 (Q157): `DatabaseSession.initialize` now takes the #111 upgrade lock around its
`create_all`, so it can raise `LedgerUpgradeBusyError` (another process held the lock for the whole
wait). Both hosts must say it in the words they already use for a busy upgrade (step 3d), never
as a traceback, so nothing the desktop shows changes."""
from __future__ import annotations

import loan_manager.main as desktop
import pytest
from loan_manager.infrastructure.alembic_migrations import LedgerUpgradeBusyError
from loan_manager.infrastructure.database.session import DatabaseSession


def _busy_initialize(monkeypatch) -> None:
    def busy(cls, db_path=None):
        raise LedgerUpgradeBusyError

    monkeypatch.setattr(DatabaseSession, "initialize", classmethod(busy))


def test_the_desktop_says_a_busy_lock_at_the_database_step_in_the_same_words(
    monkeypatch, capsys
):
    _busy_initialize(monkeypatch)
    monkeypatch.setattr(
        desktop, "_run_event_loop", lambda app, api=None: pytest.fail("must not start")
    )

    with pytest.raises(SystemExit) as left:
        desktop.main(["--no-api"])

    assert left.value.code == 1
    err = capsys.readouterr().err
    assert "Another Loan Manager window is still bringing the database up to date" in err
    assert "wait a minute, then start Loan Manager again" in err
    assert "LedgerUpgradeBusyError" not in err


def test_the_api_names_a_busy_lock_at_the_database_step_as_its_refusal(monkeypatch):
    from fastapi.testclient import TestClient
    from loan_manager.api.app import create_app
    from loan_manager.api.lifecycle import StartupError

    _busy_initialize(monkeypatch)

    with pytest.raises(StartupError) as refused, TestClient(create_app()):
        pass  # pragma: no cover

    assert str(refused.value) == (
        "another Loan Manager is still upgrading the ledger: start again soon"
    )
