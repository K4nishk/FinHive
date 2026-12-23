"""ARB D-19 item 21 (lane I): an agent-proposed report records whether the owner
changed any line before deciding. A flag only, no values."""

from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.agent.metrics import Availability
from loan_manager.application.dtos.report_dto import ReportRecordUpdateDTO
from loan_manager.application.dtos.security_dto import PaidOffRequestDTO, SecurityCreateDTO
from loan_manager.application.event_bus import EventBus
from loan_manager.application.use_cases.reports.get_reports import UpdateReportRecord
from loan_manager.application.use_cases.securities.create_security import CreateSecurity
from loan_manager.application.use_cases.securities.mark_paidoff import MarkPaidOff
from loan_manager.domain.entities.report import Report
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.domain.value_objects.status import ReportActor, ReportStatus
from loan_manager.infrastructure.database.models import ReportModel
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
    SqlAlchemyMetricsStore,
)
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def uow_factory(db_session):
    return lambda: SqlAlchemyUnitOfWork(db_session)


def _report(uow_factory, *, actor: str) -> tuple[str, int]:
    bus = EventBus()
    security = CreateSecurity(uow_factory, ReferenceIdService(), bus).execute(
        SecurityCreateDTO(
            borrower_name="B1",
            borrower_group="G1",
            depositor_name="D1",
            amount=10000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 4, 1),
        )
    )
    dto = MarkPaidOff(uow_factory, bus).execute(
        security.reference_id,
        PaidOffRequestDTO(
            paidoff_date=date(2026, 5, 1),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
        ),
    )
    with uow_factory() as uow:
        uow.session.query(ReportModel).filter(ReportModel.report_id == dto.report_id).update(
            {"actor": actor, "owner_edited": False if actor == "AGENT" else None}
        )
        uow.commit()
    return dto.report_id, dto.records[0].id


def _flag(db_session, report_id):
    db_session.expire_all()
    return db_session.query(ReportModel).filter_by(report_id=report_id).one().owner_edited


def test_agent_proposal_is_saved_as_not_edited(uow_factory) -> None:
    from loan_manager.domain.value_objects.report_id import ReportId
    from loan_manager.domain.value_objects.status import CalculationMode

    now = datetime(2026, 3, 15)
    with uow_factory() as uow:
        uow.reports.save(
            Report(
                id=None,
                report_id=ReportId("RPT_20260315_001"),
                report_mode=CalculationMode.CREATE,
                status=ReportStatus.PENDING,
                records=[],
                created_at=now,
                updated_at=now,
                actor=ReportActor.AGENT,
            )
        )
        uow.reports.save(
            Report(
                id=None,
                report_id=ReportId("RPT_20260315_002"),
                report_mode=CalculationMode.CREATE,
                status=ReportStatus.PENDING,
                records=[],
                created_at=now,
                updated_at=now,
            )
        )
        uow.commit()
        assert (
            uow.session.query(ReportModel)
            .filter_by(report_id="RPT_20260315_001")
            .one()
            .owner_edited
            is False
        )
        assert (
            uow.session.query(ReportModel)
            .filter_by(report_id="RPT_20260315_002")
            .one()
            .owner_edited
            is None
        )


def test_changing_a_line_of_an_agent_report_marks_it_owner_edited(uow_factory, db_session) -> None:
    report_id, record_id = _report(uow_factory, actor="AGENT")
    UpdateReportRecord(uow_factory).execute(
        report_id, record_id, ReportRecordUpdateDTO(interest_rate=Decimal("24"))
    )
    assert _flag(db_session, report_id) is True


def test_an_edit_that_changes_nothing_leaves_an_agent_report_unedited(
    uow_factory, db_session
) -> None:
    report_id, record_id = _report(uow_factory, actor="AGENT")
    UpdateReportRecord(uow_factory).execute(
        report_id, record_id, ReportRecordUpdateDTO(interest_rate=Decimal("12"))
    )
    assert _flag(db_session, report_id) is False


def test_editing_a_form_report_is_not_tracked(uow_factory, db_session) -> None:
    report_id, record_id = _report(uow_factory, actor="FORM")
    UpdateReportRecord(uow_factory).execute(
        report_id, record_id, ReportRecordUpdateDTO(interest_rate=Decimal("24"))
    )
    assert _flag(db_session, report_id) is None


def test_decisions_split_unedited_edited_rejected_and_untracked(
    db_session, in_memory_engine
) -> None:
    now = datetime(2026, 3, 15)

    def add(rid, status, edited, actor="AGENT"):
        db_session.add(
            ReportModel(
                report_id=rid,
                report_mode="Paidoff",
                status=status,
                actor=actor,
                owner_edited=edited,
                created_at=now,
                updated_at=now,
            )
        )

    add("RPT_1", "Approved", False)
    add("RPT_2", "Approved", False)
    add("RPT_3", "Approved", True)
    add("RPT_4", "Declined", False)
    add("RPT_5", "Approved", None)  # approved before tracking: unknown
    add("RPT_6", "Approved", None, "FORM")  # a human report: not an agent proposal
    add("RPT_7", "Pending", False)  # undecided
    db_session.commit()

    factory = sessionmaker(bind=in_memory_engine, expire_on_commit=False)
    decisions, untracked = SqlAlchemyMetricsStore(factory).proposal_decisions()
    from loan_manager.application.agent.metrics import approval_metrics

    m = approval_metrics(decisions)
    assert untracked == 1
    assert (m.approved_unedited, m.approved_after_edit, m.rejected) == (2, 1, 1)
    assert m.edit_tracking is Availability.AVAILABLE
    assert m.approved_unedited_share == Decimal("0.5000")  # 2 of 4 decided


def test_editing_an_untracked_agent_report_keeps_it_unknown(uow_factory, db_session) -> None:
    report_id, record_id = _report(uow_factory, actor="AGENT")
    with uow_factory() as uow:
        uow.session.query(ReportModel).filter_by(report_id=report_id).update({"owner_edited": None})
        uow.commit()
    UpdateReportRecord(uow_factory).execute(
        report_id, record_id, ReportRecordUpdateDTO(interest_rate=Decimal("24"))
    )
    assert _flag(db_session, report_id) is None


def test_an_edit_after_the_decision_does_not_set_the_flag(uow_factory, db_session) -> None:
    report_id, record_id = _report(uow_factory, actor="AGENT")
    with uow_factory() as uow:
        uow.session.query(ReportModel).filter_by(report_id=report_id).update({"status": "Approved"})
        uow.commit()
    UpdateReportRecord(uow_factory).execute(
        report_id, record_id, ReportRecordUpdateDTO(interest_rate=Decimal("24"))
    )
    assert _flag(db_session, report_id) is False


def test_a_declined_report_from_before_tracking_is_left_out_like_an_approved_one(
    db_session, in_memory_engine
) -> None:
    now = datetime(2026, 3, 15)
    for rid, status, edited in (
        ("RPT_1", "Declined", None),
        ("RPT_2", "Approved", None),
        ("RPT_3", "Declined", False),
        ("RPT_4", "Approved", False),
    ):
        db_session.add(
            ReportModel(
                report_id=rid,
                report_mode="Paidoff",
                status=status,
                actor="AGENT",
                owner_edited=edited,
                created_at=now,
                updated_at=now,
            )
        )
    db_session.commit()
    factory = sessionmaker(bind=in_memory_engine, expire_on_commit=False)
    decisions, untracked = SqlAlchemyMetricsStore(factory).proposal_decisions()
    from loan_manager.application.agent.metrics import approval_metrics

    m = approval_metrics(decisions)
    assert untracked == 2
    assert (m.approved, m.rejected, m.decided) == (1, 1, 2)
