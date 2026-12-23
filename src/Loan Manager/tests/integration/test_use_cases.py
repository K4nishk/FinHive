"""Integration tests for use cases using in-memory DB."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from loan_manager.application.dtos.calculation_dto import CalculationRequestDTO
from loan_manager.application.dtos.report_dto import (
    GenerateReportDTO,
    ReportRecordDTO,
    ReportRecordUpdateDTO,
)
from loan_manager.application.dtos.security_dto import (
    ExtendSecurityDTO,
    PaidOffRequestDTO,
    SecurityCreateDTO,
    SecurityFilterDTO,
    SecurityUpdateDTO,
)
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.use_cases.reports.calculate_interest import CalculateInterest
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.application.use_cases.reports.get_reports import (
    GetPendingReports,
    UpdateReportRecord,
)
from loan_manager.application.use_cases.securities.create_security import CreateSecurity
from loan_manager.application.use_cases.securities.delete_security import DeleteSecurity
from loan_manager.application.use_cases.securities.extend_security import ExtendSecurity
from loan_manager.application.use_cases.securities.get_autocomplete import GetAutocompleteValues
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.application.use_cases.securities.mark_paidoff import MarkPaidOff
from loan_manager.application.use_cases.securities.recompute_statuses import RecomputeAllStatuses
from loan_manager.application.use_cases.securities.update_security import UpdateSecurity
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    SecurityStatus,
)
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork


@pytest.fixture
def uow_factory(db_session):
    """Return a factory that creates UoW instances sharing the same session."""
    def factory():
        return SqlAlchemyUnitOfWork(db_session)
    return factory


@pytest.fixture
def event_bus():
    return EventBus()


class TestCreateSecurity:
    def test_create_security_returns_dto(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        uc = CreateSecurity(uow_factory, ref_service, event_bus)

        dto = SecurityCreateDTO(
            borrower_name="Test Borrower",
            borrower_group="Group A",
            depositor_name="Test Depositor",
            depositor_group="DG1",
            amount=50000,
            giving_date=date(2026, 1, 15),
            due_period=3,
        )

        result = uc.execute(dto)
        assert result.borrower_name == "test borrower"
        assert result.amount == 50000
        assert result.reference_id is not None
        assert result.is_active is True

    def test_create_security_with_future_giving_date_is_pending(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        uc = CreateSecurity(uow_factory, ref_service, event_bus)

        dto = SecurityCreateDTO(
            borrower_name="Future",
            borrower_group="FG",
            depositor_name="Dep",
            amount=10000,
            giving_date=date(2027, 1, 1),
            due_date=date(2027, 4, 1),
        )

        result = uc.execute(dto)
        assert result.status == SecurityStatus.PENDING

    def test_create_security_ref_id_prefix_uses_injected_clock_month(self, uow_factory, event_bus):
        """KCH-233: the ref_id's year_month prefix comes from the injected
        Clock, not the wall clock -- real today is 2026-09, so an ignored
        clock would produce a "2026_09_" prefix instead of "2020_01_".
        """
        ref_service = ReferenceIdService()
        uc = CreateSecurity(
            uow_factory, ref_service, event_bus, clock=FixedClock(date(2020, 1, 15))
        )

        dto = SecurityCreateDTO(
            borrower_name="Clocked",
            borrower_group="G1",
            depositor_name="D1",
            amount=10000,
            giving_date=date(2020, 1, 1),
            due_date=date(2020, 4, 1),
        )

        result = uc.execute(dto)
        assert result.reference_id.startswith("2020_01_")


class TestUpdateSecurity:
    def test_update_borrower_name(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        update_uc = UpdateSecurity(uow_factory)

        create_dto = SecurityCreateDTO(
            borrower_name="Original",
            borrower_group="G1",
            depositor_name="D1",
            amount=10000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 4, 1),
        )
        created = create_uc.execute(create_dto)

        update_dto = SecurityUpdateDTO(borrower_name="Updated")
        updated = update_uc.execute(created.reference_id, update_dto)
        assert updated.borrower_name == "updated"

    def test_update_nonexistent_raises(self, uow_factory):
        uc = UpdateSecurity(uow_factory)
        with pytest.raises(ValueError, match="not found"):
            uc.execute("9999_99_999", SecurityUpdateDTO(borrower_name="x"))

    def test_update_status_recompute_uses_injected_clock(self, uow_factory, event_bus):
        """KCH-233: recompute-on-update reads the injected Clock. Real today
        is 2026-09-25, well past due_date 2026-06-01, so an ignored clock
        would compute OVERDUE instead of ACTIVE.
        """
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(
            uow_factory, ref_service, event_bus, clock=FixedClock(date(2026, 1, 1)),
        )
        update_uc = UpdateSecurity(uow_factory, clock=FixedClock(date(2026, 5, 15)))

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="Clocked", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 6, 1),
        ))

        # Re-set due_date to the same value to trigger the recompute-status
        # branch (dto.due_date is not None) without changing the schedule.
        updated = update_uc.execute(
            created.reference_id, SecurityUpdateDTO(due_date=date(2026, 6, 1))
        )
        assert updated.status == SecurityStatus.ACTIVE


class TestDeleteSecurity:
    def test_delete_existing_security(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        delete_uc = DeleteSecurity(uow_factory)

        dto = SecurityCreateDTO(
            borrower_name="Delete Me",
            borrower_group="G1",
            depositor_name="D1",
            amount=10000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 4, 1),
        )
        created = create_uc.execute(dto)
        delete_uc.execute(created.reference_id)

        get_uc = GetAllSecurities(uow_factory)
        securities = get_uc.execute()
        assert len(securities) == 0

    def test_delete_nonexistent_raises(self, uow_factory):
        uc = DeleteSecurity(uow_factory)
        with pytest.raises(ValueError, match="not found"):
            uc.execute("9999_99_999")


class TestExtendSecurity:
    def test_extend_with_due_date_monthly(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        extend_uc = ExtendSecurity(uow_factory, event_bus)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        extended = extend_uc.execute(created.reference_id, ExtendSecurityDTO(
            extension_period=3, extension_period_unit="months"
        ))
        assert extended.giving_date == date(2026, 4, 1)
        assert extended.due_date == date(2026, 7, 1)

    def test_extend_with_due_date_daily(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        extend_uc = ExtendSecurity(uow_factory, event_bus)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        extended = extend_uc.execute(created.reference_id, ExtendSecurityDTO(
            extension_period=30, extension_period_unit="days"
        ))
        assert extended.giving_date == date(2026, 4, 1)
        assert extended.due_date == date(2026, 5, 1)

    def test_extend_no_due_date_requires_new_due_date(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        extend_uc = ExtendSecurity(uow_factory, event_bus)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1),
        ))

        with pytest.raises(ValueError, match="new_due_date must be provided"):
            extend_uc.execute(created.reference_id, ExtendSecurityDTO(
                extension_period=3, extension_period_unit="months"
            ))

    def test_extend_no_due_date_with_new_due_date(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        extend_uc = ExtendSecurity(uow_factory, event_bus)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1),
        ))

        extended = extend_uc.execute(created.reference_id, ExtendSecurityDTO(
            extension_period=3, extension_period_unit="months",
            new_due_date=date(2026, 9, 1),
        ))
        assert extended.due_date == date(2026, 9, 1)

    def test_extend_nonexistent_raises(self, uow_factory, event_bus):
        uc = ExtendSecurity(uow_factory, event_bus)
        with pytest.raises(ValueError, match="not found"):
            uc.execute("9999_99_999", ExtendSecurityDTO(extension_period=3))

    def test_extend_no_due_date_giving_date_uses_injected_clock(self, uow_factory, event_bus):
        """KCH-233: the no-due-date branch's new_giving_date comes from the
        injected Clock, not date.today(). Real today is 2026-09-25, so an
        ignored clock would not equal the pinned 2020-03-10.
        """
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        fixed_today = date(2020, 3, 10)
        extend_uc = ExtendSecurity(uow_factory, event_bus, clock=FixedClock(fixed_today))

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1),
        ))

        extended = extend_uc.execute(created.reference_id, ExtendSecurityDTO(
            extension_period=3, extension_period_unit="months",
            new_due_date=date(2020, 6, 10),
        ))
        assert extended.giving_date == fixed_today


class TestGetAllSecurities:
    def test_get_all_returns_active(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        get_uc = GetAllSecurities(uow_factory)

        create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        securities = get_uc.execute()
        assert len(securities) == 1

    def test_get_with_filter(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        get_uc = GetAllSecurities(uow_factory)

        create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="Alpha", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))
        create_uc.execute(SecurityCreateDTO(
            borrower_name="B2", borrower_group="Beta", depositor_name="D2",
            amount=20000, giving_date=date(2026, 2, 1), due_date=date(2026, 5, 1),
        ))

        securities = get_uc.execute(SecurityFilterDTO(borrower_group="alpha"))
        assert len(securities) == 1
        assert securities[0].borrower_name == "b1"


class TestGetAutocomplete:
    def test_unique_values(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        autocomplete_uc = GetAutocompleteValues(uow_factory)

        create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="Alpha", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))
        create_uc.execute(SecurityCreateDTO(
            borrower_name="B2", borrower_group="Beta", depositor_name="D2",
            amount=20000, giving_date=date(2026, 2, 1), due_date=date(2026, 5, 1),
        ))

        values = autocomplete_uc.execute("borrower_group")
        assert "alpha" in values
        assert "beta" in values


class TestRecomputeStatuses:
    def test_recompute_updates_changed_statuses(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        recompute_uc = RecomputeAllStatuses(uow_factory)

        # Create a security that was Active but due_date is now in the past
        create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2025, 1, 1), due_date=date(2025, 6, 1),
        ))

        count = recompute_uc.execute()
        # Status should have been recomputed (it was set during creation based on current date)
        # Since due_date 2025-06-01 < today 2026-06-30, it should be Overdue
        get_uc = GetAllSecurities(uow_factory)
        securities = get_uc.execute()
        assert securities[0].status == SecurityStatus.OVERDUE

    def test_recompute_uses_injected_clock_before_due_date(self, uow_factory, event_bus):
        """KCH-233: recompute reads the injected Clock. due_date is
        2026-06-01; real today is 2026-09-25 (past it, would give OVERDUE
        if the clock were ignored), but the injected clock is 2026-05-15
        (before it), so the correct result is ACTIVE.
        """
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(
            uow_factory, ref_service, event_bus, clock=FixedClock(date(2026, 1, 1)),
        )
        create_uc.execute(SecurityCreateDTO(
            borrower_name="B2", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 6, 1),
        ))

        recompute_uc = RecomputeAllStatuses(uow_factory, clock=FixedClock(date(2026, 5, 15)))
        recompute_uc.execute()

        get_uc = GetAllSecurities(uow_factory)
        securities = get_uc.execute()
        assert securities[0].status == SecurityStatus.ACTIVE

    def test_recompute_uses_injected_clock_after_due_date(self, uow_factory, event_bus):
        """Same security, clock pinned past due_date -> OVERDUE."""
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(
            uow_factory, ref_service, event_bus, clock=FixedClock(date(2026, 1, 1)),
        )
        create_uc.execute(SecurityCreateDTO(
            borrower_name="B3", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 6, 1),
        ))

        recompute_uc = RecomputeAllStatuses(uow_factory, clock=FixedClock(date(2026, 7, 1)))
        recompute_uc.execute()

        get_uc = GetAllSecurities(uow_factory)
        securities = get_uc.execute()
        assert securities[0].status == SecurityStatus.OVERDUE


class TestMarkPaidOff:
    def test_mark_paidoff_creates_pending_report(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        paidoff_uc = MarkPaidOff(uow_factory, event_bus)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        report = paidoff_uc.execute(created.reference_id, PaidOffRequestDTO(
            paidoff_date=date(2026, 5, 1),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            tds_flag=True,
        ))

        assert report.report_mode == CalculationMode.PAIDOFF
        assert len(report.records) == 1
        assert report.records[0].paidoff_date == date(2026, 5, 1)
        assert report.records[0].tds_amount > Decimal("0")

    def test_a_paidoff_report_uses_the_day_rule_where_30_days_is_one_month(
        self, uow_factory, event_bus
    ):
        """Q187: due 1 Apr, paid off 1 May = 30 days, so 10,000 at 12% earns exactly one month."""
        created = CreateSecurity(uow_factory, ReferenceIdService(), event_bus).execute(
            SecurityCreateDTO(
                borrower_name="B1",
                borrower_group="G1",
                depositor_name="D1",
                amount=10000,
                giving_date=date(2026, 1, 1),
                due_date=date(2026, 4, 1),
            )
        )

        paidoff_uc = MarkPaidOff(uow_factory, event_bus)
        report = paidoff_uc.execute(created.reference_id, PaidOffRequestDTO(
            paidoff_date=date(2026, 5, 1),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            tds_flag=True,
        ))

        rec = report.records[0]
        assert rec.extension_period == 30
        assert (rec.interest_amount, rec.commission_amount) == (Decimal("100.00"), Decimal("50.00"))
        assert (rec.tds_amount, rec.chq_amount) == (Decimal("10.00"), Decimal("90.00"))

    def test_mark_paidoff_no_due_date_raises(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        paidoff_uc = MarkPaidOff(uow_factory, event_bus)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1),
        ))

        with pytest.raises(ValueError, match="no due_date"):
            paidoff_uc.execute(created.reference_id, PaidOffRequestDTO(
                paidoff_date=date(2026, 5, 1),
                interest_rate=Decimal("12"),
                commission_rate=Decimal("6"),
            ))


class TestCalculateInterest:
    def test_calculate_monthly(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        calc_uc = CalculateInterest(uow_factory)

        create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        result = calc_uc.execute(CalculationRequestDTO(
            mode=CalculationMode.MONTHLY,
            filters=SecurityFilterDTO(),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            extension_period=3,
            extension_period_unit=ExtensionPeriodUnit.MONTHS,
            tds_flag=False,
        ))

        assert len(result.lines) == 1
        assert result.lines[0].interest_amount == Decimal("300.00")
        assert result.total_interest == Decimal("300.00")

    def test_calculate_daily(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        calc_uc = CalculateInterest(uow_factory)

        create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        result = calc_uc.execute(CalculationRequestDTO(
            mode=CalculationMode.DAILY,
            filters=SecurityFilterDTO(),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            extension_period=90,
            extension_period_unit=ExtensionPeriodUnit.DAYS,
            tds_flag=True,
        ))

        assert len(result.lines) == 1
        assert result.lines[0].interest_amount == Decimal("300.00")  # 10000x12x90/36000 (Q187)
        assert result.lines[0].tds_amount > Decimal("0")


class TestGenerateReport:
    def test_generate_report(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        calc_uc = CalculateInterest(uow_factory)
        gen_uc = GenerateReport(uow_factory, event_bus)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        calc_result = calc_uc.execute(CalculationRequestDTO(
            mode=CalculationMode.MONTHLY,
            filters=SecurityFilterDTO(),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            extension_period=3,
            extension_period_unit=ExtensionPeriodUnit.MONTHS,
            tds_flag=False,
        ))

        line = calc_result.lines[0]
        record_dto = ReportRecordDTO(
            id=None,
            report_id="placeholder",
            reference_id=line.reference_id,
            borrower_name=line.borrower_name,
            depositor_name=line.depositor_name,
            depositor_group=None,
            amount=line.amount,
            giving_date=line.giving_date,
            due_date=line.due_date,
            extension_period=line.extension_period,
            extension_period_unit=line.extension_period_unit,
            interest_rate=line.interest_rate,
            commission_rate=line.commission_rate,
            tds_flag=line.tds_flag,
            interest_amount=line.interest_amount,
            commission_amount=line.commission_amount,
            tds_amount=line.tds_amount,
            chq_amount=line.chq_amount,
            post_extension_giving_date=line.post_extension_giving_date,
            post_extension_due_date=line.post_extension_due_date,
            paidoff_date=None,
        )

        report = gen_uc.execute(GenerateReportDTO(
            mode=CalculationMode.MONTHLY,
            records=[record_dto],
            actor=ReportActor.FORM,
        ))

        assert report.report_id.startswith("RPT_")
        assert len(report.records) == 1

    def test_generate_report_persists_agent_fields(self, uow_factory, event_bus):
        """KCH-243: actor/user_request/turn_id round-trip through
        GenerateReport, and borrower_group/due_period (KCH-242 fields
        generate_report.py never actually mapped before this issue) survive
        a real save+reload via GetPendingReports, not just the same-call
        return DTO."""
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        gen_uc = GenerateReport(uow_factory, event_bus)
        get_reports_uc = GetPendingReports(uow_factory)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        record_dto = ReportRecordDTO(
            id=None,
            report_id="placeholder",
            reference_id=created.reference_id,
            borrower_name="B1",
            depositor_name="D1",
            depositor_group=None,
            amount=10000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 4, 1),
            extension_period=3,
            extension_period_unit=ExtensionPeriodUnit.MONTHS,
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            tds_flag=False,
            interest_amount=Decimal("300.00"),
            commission_amount=Decimal("150.00"),
            tds_amount=Decimal("0.00"),
            chq_amount=Decimal("300.00"),
            post_extension_giving_date=date(2026, 4, 1),
            post_extension_due_date=date(2026, 7, 1),
            paidoff_date=None,
            borrower_group="G1",
            due_period=3,
        )

        report = gen_uc.execute(GenerateReportDTO(
            mode=CalculationMode.MONTHLY,
            records=[record_dto],
            actor=ReportActor.AGENT,
            user_request="extend B1's security",
            turn_id="turn-1",
        ))

        assert report.actor == ReportActor.AGENT
        assert report.user_request == "extend B1's security"
        assert report.turn_id == "turn-1"
        assert report.records[0].borrower_group == "G1"
        assert report.records[0].due_period == 3

        # Reload through a SEPARATE use case/query, not the same call's
        # return value -- proves these fields were actually written, not
        # merely echoed back from the input DTO.
        reloaded = next(r for r in get_reports_uc.execute() if r.report_id == report.report_id)
        assert reloaded.actor == ReportActor.AGENT
        assert reloaded.user_request == "extend B1's security"
        assert reloaded.turn_id == "turn-1"
        assert reloaded.records[0].borrower_group == "G1"
        assert reloaded.records[0].due_period == 3


class TestGetPendingReports:
    def test_get_pending(self, uow_factory, event_bus):
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        paidoff_uc = MarkPaidOff(uow_factory, event_bus)
        get_reports_uc = GetPendingReports(uow_factory)

        created = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        paidoff_uc.execute(created.reference_id, PaidOffRequestDTO(
            paidoff_date=date(2026, 5, 1),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
        ))

        pending = get_reports_uc.execute()
        assert len(pending) == 1
        assert pending[0].report_mode == CalculationMode.PAIDOFF

    @staticmethod
    def _monthly_record_dto(ref_id: str) -> ReportRecordDTO:
        return ReportRecordDTO(
            id=None,
            report_id="placeholder",
            reference_id=ref_id,
            borrower_name="B1",
            depositor_name="D1",
            depositor_group=None,
            amount=10000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 4, 1),
            extension_period=3,
            extension_period_unit=ExtensionPeriodUnit.MONTHS,
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            tds_flag=False,
            interest_amount=Decimal("300.00"),
            commission_amount=Decimal("150.00"),
            tds_amount=Decimal("0.00"),
            chq_amount=Decimal("300.00"),
            post_extension_giving_date=date(2026, 4, 1),
            post_extension_due_date=date(2026, 7, 1),
            paidoff_date=None,
        )

    def test_conflict_ref_ids_flags_a_reference_id_shared_by_two_pending_reports(
        self, uow_factory, event_bus
    ):
        """KCH-245: two PENDING reports proposing the SAME security must each
        carry the other's shared reference_id in conflict_ref_ids -- the
        approvals tab uses this to warn before either is approved. A third,
        unrelated pending report must stay conflict-free."""
        ref_service = ReferenceIdService()
        create_uc = CreateSecurity(uow_factory, ref_service, event_bus)
        gen_uc = GenerateReport(uow_factory, event_bus)
        get_reports_uc = GetPendingReports(uow_factory)

        shared = create_uc.execute(SecurityCreateDTO(
            borrower_name="B1", borrower_group="G1", depositor_name="D1",
            amount=10000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))
        other = create_uc.execute(SecurityCreateDTO(
            borrower_name="B2", borrower_group="G2", depositor_name="D2",
            amount=20000, giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1),
        ))

        report_a = gen_uc.execute(GenerateReportDTO(
            mode=CalculationMode.MONTHLY,
            records=[self._monthly_record_dto(shared.reference_id)],
            actor=ReportActor.FORM,
        ))
        report_b = gen_uc.execute(GenerateReportDTO(
            mode=CalculationMode.MONTHLY,
            records=[self._monthly_record_dto(shared.reference_id)],
            actor=ReportActor.AGENT,
            user_request="extend it again",
            turn_id="turn-1",
        ))
        report_c = gen_uc.execute(GenerateReportDTO(
            mode=CalculationMode.MONTHLY,
            records=[self._monthly_record_dto(other.reference_id)],
            actor=ReportActor.FORM,
        ))

        pending = {r.report_id: r for r in get_reports_uc.execute()}

        assert pending[report_a.report_id].conflict_ref_ids == [shared.reference_id]
        assert pending[report_b.report_id].conflict_ref_ids == [shared.reference_id]
        assert pending[report_c.report_id].conflict_ref_ids == []

    def test_conflict_ref_ids_ignores_create_mode_none_references(self, uow_factory, event_bus):
        """CREATE-mode records all carry reference_id=None until approval
        (Report.__post_init__) -- two pending CREATE reports must never be
        flagged as conflicting with each other over that shared None."""
        gen_uc = GenerateReport(uow_factory, event_bus)
        get_reports_uc = GetPendingReports(uow_factory)

        create_record = ReportRecordDTO(
            id=None,
            report_id="placeholder",
            reference_id=None,
            borrower_name="new borrower",
            depositor_name="depositor",
            depositor_group=None,
            amount=15000,
            giving_date=None,
            due_date=None,
            extension_period=0,
            extension_period_unit=ExtensionPeriodUnit.MONTHS,
            interest_rate=Decimal("0"),
            commission_rate=Decimal("0"),
            tds_flag=False,
            interest_amount=None,
            commission_amount=None,
            tds_amount=None,
            chq_amount=None,
            post_extension_giving_date=date(2026, 4, 10),
            post_extension_due_date=date(2026, 7, 10),
            paidoff_date=None,
            borrower_group="new-group",
            due_period=3,
        )

        gen_uc.execute(GenerateReportDTO(
            mode=CalculationMode.CREATE, records=[create_record], actor=ReportActor.FORM,
        ))
        gen_uc.execute(GenerateReportDTO(
            mode=CalculationMode.CREATE, records=[create_record], actor=ReportActor.FORM,
        ))

        pending = get_reports_uc.execute()
        assert len(pending) == 2
        assert all(r.conflict_ref_ids == [] for r in pending)
