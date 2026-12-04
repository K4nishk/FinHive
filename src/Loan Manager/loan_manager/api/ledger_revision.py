"""The ledger's Alembic revision, for `GET /api/admin/health`."""

from __future__ import annotations

from alembic.runtime.migration import MigrationContext


def current_ledger_revision() -> str | None:
    """The revision stamped in the open ledger, or None when there is no ledger or it cannot
    be read. Health must always answer, so this never raises and says nothing about why."""
    try:
        from loan_manager.infrastructure.database.session import DatabaseSession

        engine = DatabaseSession.get_engine()
        if engine is None:
            return None
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    except Exception:  # noqa: BLE001 - health answers whatever the ledger is doing
        return None
