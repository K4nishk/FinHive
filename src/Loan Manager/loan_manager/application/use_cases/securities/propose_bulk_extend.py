from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from loan_manager.application.dtos.report_dto import (
    GenerateReportDTO,
    ReportDTO,
    ReportRecordDTO,
)
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import Clock
from loan_manager.application.security_dates import add_to_date
from loan_manager.application.security_errors import (
    NoDueDateToExtend,
    SecurityNotActive,
    SecurityNotFound,
)
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.domain.services.interest_calculator import InterestCalculator
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
)


class ProposeBulkExtend:
    """Extend several securities (D-C, R4.4): a MONTHLY or DAILY report in the approval queue, the
    same report the agent's `extend_overdue_batch` writes, so the owner approves it in the
    Pending tab like any other. Nothing is extended here.

    The request fails whole, and no report is made, when any id names no security, an archived
    security, or a security with no due date (a bulk extend has no way to ask for N new dates).
    A security another pending report names is NOT dropped: the approval warns (R5.10).
    """

    def __init__(
        self, uow_factory: Callable, event_bus: EventBus, clock: Clock | None = None
    ) -> None:
        self._uow_factory = uow_factory
        self._generate = GenerateReport(uow_factory, event_bus, clock)  # sets the expiry

    def execute(
        self,
        reference_ids: list[str],
        *,
        extension_period: int,
        unit: ExtensionPeriodUnit,
        interest_rate: Decimal,
        commission_rate: Decimal = Decimal("0"),
        tds_flag: bool = False,
    ) -> ReportDTO:
        return self._generate.execute_locked(
            lambda uow: self._propose(
                uow,
                reference_ids,
                extension_period=extension_period,
                unit=unit,
                interest_rate=interest_rate,
                commission_rate=commission_rate,
                tds_flag=tds_flag,
            )
        )

    @staticmethod
    def _propose(
        uow,
        reference_ids: list[str],
        *,
        extension_period: int,
        unit: ExtensionPeriodUnit,
        interest_rate: Decimal,
        commission_rate: Decimal,
        tds_flag: bool,
    ) -> GenerateReportDTO:
        records = []
        for reference_id in dict.fromkeys(reference_ids):
            security = uow.securities.get_by_reference_id(reference_id)
            if security is None:
                raise SecurityNotFound(reference_id)
            if not security.is_active:
                raise SecurityNotActive(reference_id)
            if security.due_date is None:
                raise NoDueDateToExtend(reference_id)

            interest = InterestCalculator.calculate(
                int(security.amount), interest_rate, extension_period, unit
            )
            commission = InterestCalculator.calculate(
                int(security.amount), commission_rate, extension_period, unit
            )
            tds = InterestCalculator.calculate_tds(interest) if tds_flag else Decimal("0.00")
            new_due = add_to_date(security.due_date, extension_period, unit)
            records.append(
                ReportRecordDTO(
                    id=None,
                    report_id="",
                    reference_id=str(security.reference_id),
                    borrower_name=security.borrower_name,
                    depositor_name=security.depositor_name,
                    depositor_group=security.depositor_group,
                    amount=int(security.amount),
                    giving_date=security.giving_date,
                    due_date=security.due_date,
                    extension_period=extension_period,
                    extension_period_unit=unit,
                    interest_rate=interest_rate,
                    commission_rate=commission_rate,
                    tds_flag=tds_flag,
                    interest_amount=interest,
                    commission_amount=commission,
                    tds_amount=tds,
                    chq_amount=InterestCalculator.calculate_chq(interest, tds),
                    post_extension_giving_date=security.due_date,
                    post_extension_due_date=new_due,
                    paidoff_date=None,
                    borrower_group=security.borrower_group,
                    due_period=security.due_period,
                )
            )
        mode = (
            CalculationMode.MONTHLY if unit == ExtensionPeriodUnit.MONTHS else CalculationMode.DAILY
        )
        return GenerateReportDTO(mode=mode, records=records, actor=ReportActor.FORM)
