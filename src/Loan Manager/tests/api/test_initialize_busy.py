"""Review N1 (Q157): `DatabaseSession.initialize` now takes the #111 upgrade lock around its
`create_all`, so it can raise `LedgerUpgradeBusyError` (another process held the lock for the whole
wait). The start-up must say it in the words it already uses for a busy upgrade, never as a
traceback."""
from __future__ import annotations

import pytest
from loan_manager.infrastructure.alembic_migrations import LedgerUpgradeBusyError
from loan_manager.infrastructure.database.session import DatabaseSession


def _busy_initialize(monkeypatch) -> None:
    def busy(cls, db_path=None):
        raise LedgerUpgradeBusyError

    monkeypatch.setattr(DatabaseSession, "initialize", classmethod(busy))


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
