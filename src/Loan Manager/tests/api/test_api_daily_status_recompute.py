"""Q208 (lane WEBONLY): a service left running over midnight keeps the statuses right.

The desktop recomputed statuses at each start, and it was started each morning. The web service
can run for days, so the hourly job (the report purge) recomputes them when the date changes.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from loan_manager import config, housekeeping
from loan_manager.api.app import create_app
from loan_manager.application.errors import LedgerBusyError
from loan_manager.application.use_cases.securities.recompute_statuses import RecomputeAllStatuses
from loan_manager.container import Container
from loan_manager.domain.repositories.security_repository import SecurityNotFoundError
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.seed.demo_fixture import DEMO_SECURITIES
from loan_manager.infrastructure.seed.demo_seed import seed
from sqlalchemy.exc import OperationalError

DUE = date(2027, 3, 10)


class _Clock:
    def __init__(self, today: date) -> None:
        self.day = today

    def today(self) -> date:
        return self.day

    def now(self) -> datetime:
        return datetime.combine(self.day, datetime.min.time(), tzinfo=timezone.utc)


@pytest.fixture
def ledger():
    """A real Container with one security that falls due on `DUE`, the clock on the day before."""
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()
    container.upgrade_ledger()
    security = replace(
        DEMO_SECURITIES[0],
        giving_date=DUE - timedelta(days=30),
        due_date=DUE,
        paidoff_date=None,
    )
    container.clock = _Clock(DUE - timedelta(days=1))
    seed(DatabaseSession.get_session, today=container.clock.today(), securities=[security])

    def status() -> str:
        with container.get_uow() as uow:
            return uow.securities.get_all_active()[0].status.value

    yield container, status
    container.shutdown()


def _wait_for(check, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_the_hourly_job_recomputes_statuses_after_midnight(ledger):
    container, status = ledger
    before = status()

    with TestClient(create_app(container, purge_every=0.02)):
        time.sleep(0.2)  # some ticks on the same day
        same_day = status()
        container.clock.day = DUE  # midnight passed
        turned = _wait_for(lambda: status() == "Overdue")

    assert (before, same_day, turned) == ("Active", "Active", True)


def test_the_statuses_are_recomputed_once_a_day_not_at_every_tick(ledger, monkeypatch):
    container, _status = ledger
    days: list[date] = []
    monkeypatch.setattr(
        housekeeping, "recompute_statuses", lambda c: days.append(c.clock.today())
    )
    job = housekeeping.DailyStatusRecompute(container)

    for _ in range(3):
        job.run()
    container.clock.day = DUE
    for _ in range(3):
        job.run()

    assert days == [DUE - timedelta(days=1), DUE]


def test_a_recompute_that_fails_is_tried_again_and_logs_the_type_only(
    ledger, monkeypatch, caplog
):
    container, _status = ledger
    calls: list[int] = []

    def flaky(_container):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bad row for zorbaxquill")

    monkeypatch.setattr(housekeeping, "recompute_statuses", flaky)
    job = housekeeping.DailyStatusRecompute(container)

    with caplog.at_level(logging.WARNING):
        job.run()
        job.run()
        job.run()

    assert len(calls) == 2  # failed once, succeeded once, then quiet for the day
    assert "status recompute failed (RuntimeError)" in caplog.text
    assert "zorbaxquill" not in caplog.text


def test_the_hosted_service_is_left_as_it_was(ledger, monkeypatch):
    """Lane rule: hosted behaviour does not change unless the brief says so."""
    container, status = ledger
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv("FINHIVE_ALLOWED_HOSTS", "testserver")
    ran: list[int] = []
    monkeypatch.setattr(housekeeping, "recompute_statuses", lambda c: ran.append(1))

    with TestClient(create_app(container, purge_every=0.02)):
        time.sleep(0.2)

    assert ran == []


# ---- a user writes while the recompute runs (review M1) ----------------------------------------


def _move_the_due_date(security):
    return replace(security, due_date=date(2041, 1, 1), status=SecurityStatus.ACTIVE)


def _pay_it_off(security):
    return replace(security, status=SecurityStatus.PAIDOFF, is_active=False)


@pytest.mark.parametrize("edit", [_move_the_due_date, _pay_it_off])
def test_a_write_made_while_the_recompute_runs_is_not_overwritten(ledger, monkeypatch, edit):
    """The recompute runs while people work: whatever a user writes between its read and its
    update must be what the ledger holds afterwards."""
    container, _status = ledger
    with container.get_uow() as uow:
        ref = str(uow.securities.get_all_active()[0].reference_id)
    wanted = None

    def user_writes() -> None:
        nonlocal wanted
        deadline = time.monotonic() + 30
        while True:
            try:
                with container.get_uow() as uow:
                    changed = edit(uow.securities.get_by_reference_id(ref))
                    uow.securities.update(changed)
                    uow.commit()
                wanted = (changed.status, changed.due_date, changed.is_active)
                return
            # busy, or "changed by someone else": the person reloads and clicks again
            except (OperationalError, LedgerBusyError, SecurityNotFoundError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    writer = threading.Thread(target=user_writes)
    compute = StatusEngine.compute

    def compute_after_the_user_writes(*args):
        if writer.ident is None:  # once, after the recompute has read the securities
            writer.start()
            writer.join(timeout=1.0)  # a locked-out writer is still waiting after this
        return compute(*args)

    monkeypatch.setattr(StatusEngine, "compute", staticmethod(compute_after_the_user_writes))
    container.clock.day = DUE

    RecomputeAllStatuses(container.get_uow, clock=container.clock).execute()
    writer.join(timeout=40)

    with container.get_uow() as uow:
        got = uow.securities.get_by_reference_id(ref)
    assert (got.status, got.due_date, got.is_active) == wanted
