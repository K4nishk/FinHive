"""A report's records keep their order after an edit (STACK-FIX item 4, PG review S4).

Postgres moves an updated row in its heap, so a read with no ORDER BY lists an edited record last
(the probe gave [2, 3, 1] after an UPDATE of row 1). SQLite keeps rowid order and hides it. The
`db_session` fixture is whichever database the run uses, so this proves it on Postgres when
`FINHIVE_TEST_POSTGRES_URL` is set.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from loan_manager.domain.entities.report import Report, ReportRecord
from loan_manager.domain.value_objects.report_id import ReportId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportStatus,
)
from loan_manager.infrastructure.repositories.sqlalchemy_report_repo import (
    SqlAlchemyReportRepository,
)

_NOW = datetime(2026, 3, 15, 12, 0, 0)


def _record(report_id: str, n: int) -> ReportRecord:
    return ReportRecord(
        id=None,
        report_id=report_id,
        reference_id=f"2026_03_00{n}",
        borrower_name="asha traders",
        depositor_name=f"depositor {n}",
        depositor_group=None,
        amount=10000 * n,
        giving_date=date(2026, 1, 1),
        due_date=date(2026, 4, 1),
        extension_period=3,
        extension_period_unit=ExtensionPeriodUnit.MONTHS,
        interest_rate=Decimal("12.00"),
        commission_rate=Decimal("3.00"),
        tds_flag=False,
        interest_amount=Decimal("300.00"),
        commission_amount=Decimal("75.00"),
        tds_amount=Decimal("0.00"),
        chq_amount=Decimal("300.00"),
        post_extension_giving_date=date(2026, 4, 1),
        post_extension_due_date=date(2026, 7, 1),
        paidoff_date=None,
    )


def _saved_report(session, report_id: str) -> list[int]:
    repo = SqlAlchemyReportRepository(session)
    repo.save(
        Report(
            id=None,
            report_id=ReportId(report_id),
            report_mode=CalculationMode.MONTHLY,
            status=ReportStatus.PENDING,
            records=[_record(report_id, n) for n in (1, 2, 3)],
            created_at=_NOW,
            updated_at=_NOW,
        )
    )
    session.commit()
    ids = [r.id for r in repo.get_by_report_id(report_id).records]
    assert ids == sorted(ids) and len(ids) == 3
    return ids


def test_an_edit_does_not_move_a_record_in_the_detail_read(db_session) -> None:
    ids = _saved_report(db_session, "RPT_20260315_001")
    repo = SqlAlchemyReportRepository(db_session)
    repo.update_record(ids[0], {"reference_id": "2026_03_099"})  # an indexed column: a new tuple
    db_session.commit()
    db_session.expire_all()  # read the rows back from the database, not from the session

    after = SqlAlchemyReportRepository(db_session).get_by_report_id("RPT_20260315_001")
    assert [r.id for r in after.records] == ids


def test_an_edit_does_not_move_a_record_in_the_pending_list(db_session) -> None:
    ids = _saved_report(db_session, "RPT_20260315_002")
    repo = SqlAlchemyReportRepository(db_session)
    repo.update_record(ids[0], {"reference_id": "2026_03_099"})  # an indexed column: a new tuple
    db_session.commit()
    db_session.expire_all()

    (pending,) = SqlAlchemyReportRepository(db_session).get_all_pending()
    assert [r.id for r in pending.records] == ids


def test_pending_reports_come_back_in_the_order_they_were_made(db_session) -> None:
    first = _saved_report(db_session, "RPT_20260315_003")
    repo = SqlAlchemyReportRepository(db_session)
    repo.save(
        Report(
            id=None,
            report_id=ReportId("RPT_20260315_004"),
            report_mode=CalculationMode.MONTHLY,
            status=ReportStatus.PENDING,
            records=[_record("RPT_20260315_004", 1)],
            created_at=_NOW,
            updated_at=_NOW,
        )
    )
    db_session.commit()
    assert first
    from loan_manager.infrastructure.database.models import ReportModel

    header = db_session.query(ReportModel).filter_by(report_id="RPT_20260315_003").one()
    header.updated_at = datetime(2026, 3, 16, 9, 0, 0)  # an UPDATE: Postgres moves that row
    db_session.commit()
    db_session.expire_all()

    listed = [str(r.report_id) for r in SqlAlchemyReportRepository(db_session).get_all_pending()]
    assert listed == ["RPT_20260315_003", "RPT_20260315_004"]
