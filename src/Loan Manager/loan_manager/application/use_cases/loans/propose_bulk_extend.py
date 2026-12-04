from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

from dateutil.relativedelta import relativedelta

from loan_manager.application.dtos.report_dto import (
    GenerateReportDTO,
    ReportDTO,
    ReportRecordDTO,
)
from loan_manager.application.event_bus import EventBus
from loan_manager.application.loan_errors import LoanNotActive, LoanNotFound, NoDueDateToExtend
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.domain.services.interest_calculator import InterestCalculator
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
)


class ProposeBulkExtend:
    """Extend several loans (D-C, R4.4): a MONTHLY or DAILY report in the approval queue, the
    same report the agent's `extend_overdue_batch` writes, so the owner approves it in the
    Pending tab like any other. Nothing is extended here.

    The request fails whole, and no report is made, when any id names no loan, an archived
    loan, or a loan with no due date (a bulk extend has no way to ask for N new dates).
    A loan another pending report names is NOT dropped: the approval warns (R5.10).
    """

    def __init__(self, uow_factory: Callable, event_bus: EventBus) -> None:
        self._uow_factory = uow_factory
        self._generate = GenerateReport(uow_factory, event_bus)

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
        records = []
        with self._uow_factory() as uow:
            for reference_id in dict.fromkeys(reference_ids):
                loan = uow.loans.get_by_reference_id(reference_id)
                if loan is None:
                    raise LoanNotFound(reference_id)
                if not loan.is_active:
                    raise LoanNotActive(reference_id)
                if loan.due_date is None:
                    raise NoDueDateToExtend(reference_id)

                interest = InterestCalculator.calculate(
                    int(loan.amount), interest_rate, extension_period, unit
                )
                commission = InterestCalculator.calculate(
                    int(loan.amount), commission_rate, extension_period, unit
                )
                tds = InterestCalculator.calculate_tds(interest) if tds_flag else Decimal("0.00")
                if unit == ExtensionPeriodUnit.MONTHS:
                    new_due = loan.due_date + relativedelta(months=extension_period)
                else:
                    new_due = loan.due_date + timedelta(days=extension_period)
                records.append(
                    ReportRecordDTO(
                        id=None,
                        report_id="",
                        reference_id=str(loan.reference_id),
                        borrower_name=loan.borrower_name,
                        depositor_name=loan.depositor_name,
                        depositor_group=loan.depositor_group,
                        amount=int(loan.amount),
                        giving_date=loan.giving_date,
                        due_date=loan.due_date,
                        extension_period=extension_period,
                        extension_period_unit=unit,
                        interest_rate=interest_rate,
                        commission_rate=commission_rate,
                        tds_flag=tds_flag,
                        interest_amount=interest,
                        commission_amount=commission,
                        tds_amount=tds,
                        chq_amount=InterestCalculator.calculate_chq(interest, tds),
                        post_extension_giving_date=loan.due_date,
                        post_extension_due_date=new_due,
                        paidoff_date=None,
                        borrower_group=loan.borrower_group,
                        due_period=loan.due_period,
                    )
                )
        mode = (
            CalculationMode.MONTHLY if unit == ExtensionPeriodUnit.MONTHS else CalculationMode.DAILY
        )
        return self._generate.execute(
            GenerateReportDTO(mode=mode, records=records, actor=ReportActor.FORM)
        )
