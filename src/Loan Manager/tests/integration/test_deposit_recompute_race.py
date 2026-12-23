"""Wave 5 merge (DEPOSITS + WEBONLY): a deposit a person writes between the recompute's read and
its update is what the ledger holds afterwards. On SQLite (the write lock) and, with
`FINHIVE_TEST_POSTGRES_URL` set, on Postgres (`SELECT ... FOR UPDATE`). Made-up data only.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import date, datetime

import pytest
from loan_manager import config
from loan_manager.application.errors import LedgerBusyError
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.use_cases.securities.recompute_statuses import RecomputeAllStatuses
from loan_manager.domain.entities.security import Security
from loan_manager.domain.repositories.security_repository import SecurityNotFoundError
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from sqlalchemy.exc import OperationalError

from tests import postgres_support as pg

REF = "D2026_01_1"


@pytest.fixture(params=["sqlite", "postgres"])
def uow_factory(request, monkeypatch):
    def factory():
        return SqlAlchemyUnitOfWork(DatabaseSession.get_session())

    if request.param == "sqlite":
        monkeypatch.delenv(config.DATABASE_URL_ENV, raising=False)
        DatabaseSession.initialize(config.DB_PATH)
        yield factory
        DatabaseSession.get_engine().dispose()
        return
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        monkeypatch.setenv(config.DATABASE_URL_ENV, url.render_as_string(hide_password=False))
        DatabaseSession.initialize()
        try:
            yield factory
        finally:
            DatabaseSession.get_engine().dispose()


def test_a_deposit_written_while_the_recompute_runs_is_not_overwritten(uow_factory, monkeypatch):
    with uow_factory() as uow:
        uow.deposits.add(
            Security(
                id=None,
                reference_id=ReferenceId(REF),
                borrower_name="made up",
                borrower_group="grp",
                depositor_name="someone",
                depositor_group=None,
                amount=Money(100),
                giving_date=date(2026, 1, 1),
                due_period=None,
                due_date=date(2026, 2, 1),
                status=SecurityStatus.ACTIVE,  # past due: the recompute will write Overdue
                is_active=True,
                created_at=datetime(2026, 1, 1),
                updated_at=datetime(2026, 1, 1),
            )
        )
        uow.commit()
    wanted = (SecurityStatus.ACTIVE, date(2027, 1, 1))

    def user_writes() -> None:
        deadline = time.monotonic() + 30
        while True:
            try:
                with uow_factory() as uow:
                    row = uow.deposits.get_by_reference_id(REF)
                    uow.deposits.update(replace(row, status=wanted[0], due_date=wanted[1]))
                    uow.commit()
                return
            # busy, or "changed by someone else": the person reloads and clicks again
            except (OperationalError, LedgerBusyError, SecurityNotFoundError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    writer = threading.Thread(target=user_writes)
    compute = StatusEngine.compute

    def compute_after_the_user_writes(*args):
        if writer.ident is None:  # once, after the recompute has read the deposit
            writer.start()
            writer.join(timeout=1.0)  # a locked-out writer is still waiting after this
        return compute(*args)

    monkeypatch.setattr(StatusEngine, "compute", staticmethod(compute_after_the_user_writes))

    RecomputeAllStatuses(uow_factory, clock=FixedClock(date(2026, 3, 1))).execute()
    writer.join(timeout=40)

    assert not writer.is_alive() and writer.ident is not None
    with uow_factory() as uow:
        got = uow.deposits.get_by_reference_id(REF)
    assert (got.status, got.due_date) == wanted
