"""The app's start-up steps on a Postgres ledger (lane PG, slice 3).

Each test gets a database of its own on the server that `FINHIVE_TEST_POSTGRES_URL` names, and
skips when it is unset.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from loan_manager import config
from loan_manager.container import Container, LedgerBackupError
from loan_manager.infrastructure.alembic_migrations import pending_upgrade
from loan_manager.infrastructure.database.session import DatabaseSession
from sqlalchemy.engine import URL

from tests import postgres_support as pg


@pytest.fixture
def pg_ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """`FINHIVE_DATABASE_URL` set to a fresh database, as the hosted service runs."""
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        monkeypatch.setenv(config.DATABASE_URL_ENV, url.render_as_string(hide_password=False))
        try:
            yield url
        finally:
            engine = DatabaseSession.get_engine()
            if engine is not None:
                engine.dispose()


def test_the_ledger_upgrade_runs_on_postgres_with_no_file_to_copy(pg_ledger: URL) -> None:
    DatabaseSession.initialize()
    engine = DatabaseSession.get_engine()
    assert engine.dialect.name == "postgresql"
    container = Container()
    try:
        try:
            container.upgrade_ledger()
        except LedgerBackupError:
            pytest.fail("the upgrade asked for a file copy of a server database")
        assert pending_upgrade(engine) is None
    finally:
        container.shutdown()


def test_a_writer_that_cannot_get_the_write_lock_is_told_the_ledger_is_busy(
    pg_ledger: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite gives up after its busy timeout and the API answers 503 `ledger_busy`. On Postgres
    the advisory lock must give up too (`lock_timeout`), never wait for ever."""
    import time

    import loan_manager.infrastructure.database.unit_of_work as uow_module
    from loan_manager.application.errors import LedgerBusyError

    DatabaseSession.initialize()
    monkeypatch.setattr(uow_module, "POSTGRES_LOCK_WAIT_MS", 300, raising=False)
    holder = uow_module.SqlAlchemyUnitOfWork(DatabaseSession.get_session())
    waiter = uow_module.SqlAlchemyUnitOfWork(DatabaseSession.get_session())
    outcome: list[str] = []
    try:
        holder.lock_for_write()
        started = time.monotonic()

        def wait_for_lock() -> None:
            try:
                waiter.lock_for_write()
                outcome.append("locked")
            except LedgerBusyError:
                outcome.append("busy")

        import threading

        worker = threading.Thread(target=wait_for_lock, daemon=True)
        worker.start()
        worker.join(5)
        waited = time.monotonic() - started
    finally:
        holder.rollback()  # ends the holder's transaction: a waiter still blocked gets the lock
        worker.join(5)
        waiter.rollback()
        holder.session.close()
        waiter.session.close()
    assert outcome == ["busy"], f"after {waited:.1f} s: {outcome or 'still waiting'}"
