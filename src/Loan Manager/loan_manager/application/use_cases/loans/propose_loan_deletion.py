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
from loan_manager.application.loan_errors import LoanNotActive, LoanNotFound
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
)


class ProposeLoanDeletion:
    """Bulk delete (Q33): put a DELETE report in the approval queue, one record per loan.

    Nothing is deleted here. `ApproveReport` deletes the loans when the owner approves, and
    warns first about a loan another pending report names (R5.10). Each record is a snapshot of
    the loan (names, groups, amount, dates, due period), as the other modes' records are. Every
    id must name a loan: one that does not fails the whole request and no report is made. With
    `refuse_archived` (the API, Q50) an archived loan fails it too.

    Every read and the report's id run under one write lock (`GenerateReport.execute_locked`).
    """

    def __init__(
        self, uow_factory: Callable, event_bus: EventBus, clock: Clock | None = None
    ) -> None:
        self._uow_factory = uow_factory
        self._generate = GenerateReport(uow_factory, event_bus, clock)  # sets the expiry

    def execute(self, reference_ids: list[str], refuse_archived: bool = False) -> ReportDTO:
        return self._generate.execute_locked(
            lambda uow: self._propose(uow, reference_ids, refuse_archived)
        )

    @staticmethod
    def _propose(uow, reference_ids: list[str], refuse_archived: bool) -> GenerateReportDTO:
        records = []
        for reference_id in dict.fromkeys(reference_ids):  # in order, each once
            loan = uow.loans.get_by_reference_id(reference_id)
            if loan is None:
                raise LoanNotFound(reference_id)
            if refuse_archived and not loan.is_active:
                raise LoanNotActive(reference_id)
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
                    extension_period=0,
                    extension_period_unit=ExtensionPeriodUnit.MONTHS,
                    interest_rate=Decimal("0"),
                    commission_rate=Decimal("0"),
                    tds_flag=False,
                    interest_amount=None,
                    commission_amount=None,
                    tds_amount=None,
                    chq_amount=None,
                    post_extension_giving_date=None,
                    post_extension_due_date=None,
                    paidoff_date=None,
                    borrower_group=loan.borrower_group,
                    due_period=loan.due_period,
                )
            )
        return GenerateReportDTO(
            mode=CalculationMode.DELETE, records=records, actor=ReportActor.FORM
        )
