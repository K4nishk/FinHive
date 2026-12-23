from __future__ import annotations

from decimal import Decimal
from typing import Callable

from finhive_app.application.dtos.report_dto import GenerateReportDTO, ReportDTO, ReportRecordDTO
from finhive_app.application.dtos.security_dto import PaidOffRequestDTO
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.security_errors import (
    NoDueDate,
    PaidoffAlreadyPending,
    SecurityNotActive,
    SecurityNotFound,
)
from finhive_app.application.use_cases.reports.generate_report import GenerateReport
from finhive_app.domain.events.security_events import SecurityPaidOffRequested
from finhive_app.domain.services.interest_calculator import InterestCalculator
from finhive_app.domain.services.report_figures import work_out
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportList,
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

    def execute(
        self,
        reference_id: str,
        dto: PaidOffRequestDTO,
        list_name: ReportList = ReportList.SECURITIES,
    ) -> ReportDTO:
        saved = self._generate.execute_locked(
            lambda uow: self._propose(uow, reference_id, dto, list_name)
        )
        self._event_bus.publish(
            SecurityPaidOffRequested(reference_id=reference_id, report_id=saved.report_id)
        )
        return saved

    @staticmethod
    def _propose(
        uow, reference_id: str, dto: PaidOffRequestDTO, list_name: ReportList
    ) -> GenerateReportDTO:
        rows = uow.deposits if list_name is ReportList.DEPOSITS else uow.securities
        security = rows.get_by_reference_id(reference_id)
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
        if list_name is ReportList.DEPOSITS:  # whole rupees, a 365-day year
            figures = work_out(
                list_name,
                int(security.amount),
                dto.interest_rate,
                dto.commission_rate,
                abs(extension_period),
                ExtensionPeriodUnit.DAYS,
                dto.tds_flag,
            )
            interest_amount, commission_amount = figures.interest, figures.commission
            tds_amount, chq_amount = figures.tds, figures.chq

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
            mode=CalculationMode.PAIDOFF,
            list_name=list_name,
            records=[record],
            actor=ReportActor.FORM,
        )
