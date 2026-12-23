"""One process of `test_desktop_and_service_one_ledger.py` (lane SYNC, Q125): its own interpreter,
its own engine, the same ledger file and the same data folder (key, backups) as the other one.

usage: python _one_ledger_child.py <mode> <db file> <ready file> <go file> [count]
modes:
  key          open the ledger and make the key file (no gate); the race modes then share it
  seed-expired make <count> reports that expired a minute ago and 2 that have a day left (no gate)
  service      the web service's start-up (`web_service.start_up`: key, refusals, upgrade under
               the #111 lock, metrics, status recompute), then shut down; its gate is just
               before the upgrade, where the desktop's own child waits too
  write        <count> securities through `CreateSecurity`, as the desktop's form and the web's POST do
  purge        `purge_expired_reports` once, as each host's start-up does
  backup       <count> ledger backups through `BackupService`, timing each copy
Every race mode waits at a gate (the go file) so both processes start together, and prints one
line `RESULT {json}`: ok, or the error TYPE only, plus what the mode saw.
Environment: FINHIVE_DATA_DIR (shared), FINHIVE_DB_PATH (the ledger, for the service mode).
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

mode, db, ready, go = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
count = int(sys.argv[5]) if len(sys.argv) > 5 else 0
seen: dict = {}


def gate() -> None:
    ready.write_text("ready")
    while not go.exists():  # every process leaves the gate together
        time.sleep(0.001)


def report(rid: str, expires: datetime, container: Container) -> None:
    from loan_manager.domain.entities.report import Report
    from loan_manager.domain.value_objects.report_id import ReportId
    from loan_manager.domain.value_objects.status import (
        CalculationMode,
        ReportActor,
        ReportStatus,
    )
    from loan_manager.infrastructure.database.models import ReportModel

    made = datetime(2026, 5, 1)
    with container.get_uow() as uow:
        uow.reports.save(
            Report(
                id=None,
                report_id=ReportId(rid),
                report_mode=CalculationMode.MONTHLY,
                status=ReportStatus.APPROVED,
                records=[],
                created_at=made,
                updated_at=made,
                actor=ReportActor.FORM,
            )
        )
        uow.commit()
    with container.get_uow() as uow:
        uow.session.query(ReportModel).filter(ReportModel.report_id == rid).update(
            {"expires_at": expires.replace(tzinfo=None)}, synchronize_session=False
        )
        uow.commit()


def run_service() -> None:
    from loan_manager import web_service

    upgrade = Container.upgrade_ledger

    def at_the_gate_then_upgrade(self) -> None:  # both processes reach the upgrade together
        gate()
        upgrade(self)

    Container.upgrade_ledger = at_the_gate_then_upgrade
    container, _ = web_service.start_up()
    container.shutdown()


def run_desktop_like(work) -> None:
    DatabaseSession.initialize(db)
    container = Container()
    try:
        container.get_key_ring()
        container.upgrade_ledger()
        engine = DatabaseSession.get_engine()
        with engine.connect() as connection:  # what every connection of this process runs with
            seen["journal_mode"] = connection.exec_driver_sql("PRAGMA journal_mode").scalar()
            seen["busy_timeout"] = connection.exec_driver_sql("PRAGMA busy_timeout").scalar()
        work(container)
    finally:
        container.shutdown()


def seed_expired(container: Container) -> None:
    now = datetime.now(timezone.utc)
    for n in range(count):
        report(f"RPT_20260501_{n + 1:03d}", now - timedelta(minutes=1), container)
    for n in (901, 902):
        report(f"RPT_20260501_{n}", now + timedelta(days=1), container)


def write(container: Container) -> None:
    from loan_manager.application.dtos.security_dto import SecurityCreateDTO
    from loan_manager.application.use_cases.securities.create_security import CreateSecurity
    from loan_manager.domain.services.reference_id_service import ReferenceIdService

    create = CreateSecurity(container.get_uow, ReferenceIdService(), container.event_bus)
    gate()
    made = []
    for n in range(count):
        dto = SecurityCreateDTO(
            borrower_name=f"borrower {n}",
            borrower_group="g1",
            depositor_name="depositor",
            amount=1000 + n,
            giving_date=date(2026, 12, 1),
            due_period=1,
        )
        made.append(create.execute(dto).reference_id)
    seen["created"] = made


def purge(container: Container) -> None:
    from loan_manager.application.use_cases.reports.purge_expired_reports import (
        purge_expired_reports,
    )

    gate()
    seen["deleted"] = purge_expired_reports(container.get_uow, container.clock)


def backup(container: Container) -> None:
    import sqlite3

    import loan_manager.infrastructure.recovery.backup_service as backups

    class TimedConnection:
        """sqlite3's connection, with each `backup()` call timed (the copy itself)."""

        def __init__(self, inner) -> None:
            self._inner = inner

        def backup(self, target) -> None:
            began = time.time()
            time.sleep(0.05)  # widen the copy, so two that are not kept apart overlap
            self._inner.backup(target._inner if isinstance(target, TimedConnection) else target)
            seen.setdefault("copies", []).append([began, time.time()])

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def connect(*args, **kwargs) -> TimedConnection:
        return TimedConnection(sqlite3.connect(*args, **kwargs))

    backups.sqlite3 = type("TimedSqlite3", (), {"connect": staticmethod(connect)})
    gate()
    seen["files"] = [backups.BackupService().create_backup(db).name for _ in range(count)]


try:
    if mode == "key":
        DatabaseSession.initialize(db)
        Container().get_key_ring()
    elif mode == "seed-expired":
        run_desktop_like(seed_expired)
    elif mode == "service":
        run_service()
    else:
        run_desktop_like({"write": write, "purge": purge, "backup": backup}[mode])
except Exception as exc:  # noqa: BLE001 - reported by type only, as the apps do
    print("RESULT " + json.dumps({"ok": False, "error": type(exc).__name__, **seen}), flush=True)
    sys.exit(1)
print("RESULT " + json.dumps({"ok": True, **seen}), flush=True)
