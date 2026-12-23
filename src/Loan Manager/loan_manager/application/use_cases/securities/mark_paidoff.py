from __future__ import annotations

from decimal import Decimal
from typing import Callable

from loan_manager.application.dtos.report_dto import GenerateReportDTO, ReportDTO, ReportRecordDTO
from loan_manager.application.dtos.security_dto import PaidOffRequestDTO
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import Clock
from loan_manager.application.security_errors import (
    NoDueDate,
    PaidoffAlreadyPending,
    SecurityNotActive,
    SecurityNotFound,
)
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.domain.events.security_events import SecurityPaidOffRequested
from loan_manager.domain.services.interest_calculator import InterestCalculator
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
)


class MarkPaidOff:
    """Propose a Daily paid-off report for one security. The security is archived only when the owner
    approves it.

    The security read, the check for a report already waiting, and the report's own id run under
    one write lock (`GenerateReport.execute_locked`), so two requests at once make one report
    and the other is `PaidoffAlreadyPending`, not a duplicate or a failed insert.
    """

    def __init__(
        self, uow_factory: Callable, event_bus: EventBus, clock: Clock | None = None
    ) -> None:
        self._generate = GenerateReport(uow_factory, event_bus, clock)  # sets the expiry
        self._event_bus = event_bus

    def execute(self, reference_id: str, dto: PaidOffRequestDTO) -> ReportDTO:
        saved = self._generate.execute_locked(lambda uow: self._propose(uow, reference_id, dto))
        self._event_bus.publish(
            SecurityPaidOffRequested(reference_id=reference_id, report_id=saved.report_id)
        )
        return saved

    @staticmethod
    def _propose(uow, reference_id: str, dto: PaidOffRequestDTO) -> GenerateReportDTO:
        security = uow.securities.get_by_reference_id(reference_id)
        if security is None:
            raise SecurityNotFound(reference_id)

        if not security.is_active:
            raise SecurityNotActive(reference_id)

        if security.due_date is None:
            raise NoDueDate(reference_id)

        # Check no existing pending Paidoff report for this security
        for report in uow.reports.get_all_pending():
            if report.report_mode == CalculationMode.PAIDOFF:
                for rec in report.records:
                    if rec.reference_id == reference_id:
                        raise PaidoffAlreadyPending(reference_id)

        # Calculate extension_period as days between paidoff_date and due_date
        extension_period = (dto.paidoff_date - security.due_date).days

        # Calculate amounts using Daily formula
        interest_amount = InterestCalculator.calculate_daily(
            int(security.amount), dto.interest_rate, abs(extension_period)
        )
        commission_amount = InterestCalculator.calculate_daily(
            int(security.amount), dto.commission_rate, abs(extension_period)
        )
        tds_amount = (
            InterestCalculator.calculate_tds(interest_amount) if dto.tds_flag else Decimal("0.00")
        )
        chq_amount = InterestCalculator.calculate_chq(interest_amount, tds_amount)

        record = ReportRecordDTO(
            id=None,
            report_id="",
            reference_id=reference_id,
            borrower_name=security.borrower_name,
            depositor_name=security.depositor_name,
            depositor_group=security.depositor_group,
            amount=int(security.amount),
            giving_date=security.giving_date,
            due_date=security.due_date,
            extension_period=extension_period,
            extension_period_unit=ExtensionPeriodUnit.DAYS,
            interest_rate=dto.interest_rate,
            commission_rate=dto.commission_rate,
            tds_flag=dto.tds_flag,
            interest_amount=interest_amount,
            commission_amount=commission_amount,
            tds_amount=tds_amount,
            chq_amount=chq_amount,
            post_extension_giving_date=None,
            post_extension_due_date=None,
            paidoff_date=dto.paidoff_date,
        )
        return GenerateReportDTO(
            mode=CalculationMode.PAIDOFF, records=[record], actor=ReportActor.FORM
        )
