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
from loan_manager.application.security_errors import SecurityNotActive, SecurityNotFound
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
)


class ProposeSecurityDeletion:
    """Bulk delete (Q33): put a DELETE report in the approval queue, one record per security.

    Nothing is deleted here. `ApproveReport` deletes the securities when the owner approves, and
    warns first about a security another pending report names (R5.10). Each record is a snapshot of
    the security (names, groups, amount, dates, due period), as the other modes' records are. Every
    id must name a security: one that does not fails the whole request and no report is made. With
    `refuse_archived` (the API, Q50) an archived security fails it too.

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
            security = uow.securities.get_by_reference_id(reference_id)
            if security is None:
                raise SecurityNotFound(reference_id)
            if refuse_archived and not security.is_active:
                raise SecurityNotActive(reference_id)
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
                    borrower_group=security.borrower_group,
                    due_period=security.due_period,
                )
            )
        return GenerateReportDTO(
            mode=CalculationMode.DELETE, records=records, actor=ReportActor.FORM
        )
