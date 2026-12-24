from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from finhive_app.application.dtos.report_dto import (
    GenerateReportDTO,
    ReportDTO,
    ReportRecordDTO,
)
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.security_dates import add_to_date, check_within_range
from finhive_app.application.security_errors import (
    DepositInPendingReport,
    NoDueDateToExtend,
    SecurityNotActive,
    SecurityNotFound,
)
from finhive_app.application.use_cases.reports.generate_report import GenerateReport
from finhive_app.domain.services.report_figures import work_out
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportList,
)


class ProposeBulkExtend:
    """Extend several securities (D-C, R4.4): a MONTHLY or DAILY report in the approval queue, the
    same report the agent's `extend_overdue_batch` writes, so the owner approves it in the
    Pending tab like any other. Nothing is extended here.

    The request fails whole, and no report is made, when any id names no security, an archived
    security, or a security with no due date (a bulk extend has no way to ask for N new dates).
    A security another pending report names is NOT dropped: the approval warns (R5.10). A deposit
    in any pending report is refused: the check and the write share one lock, so two requests at
    once make one report.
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
        list_name: ReportList = ReportList.SECURITIES,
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
                list_name=list_name,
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
        list_name: ReportList,
    ) -> GenerateReportDTO:
        records = []
        waiting = (
            uow.reports.get_pending_reference_ids() if list_name is ReportList.DEPOSITS else set()
        )
        for reference_id in dict.fromkeys(reference_ids):
            rows = uow.deposits if list_name is ReportList.DEPOSITS else uow.securities
            security = rows.get_by_reference_id(reference_id)
            if security is None:
                raise SecurityNotFound(reference_id)
            if not security.is_active:
                raise SecurityNotActive(reference_id)
            if reference_id in waiting:
                raise DepositInPendingReport(reference_id)
            if security.due_date is None:
                raise NoDueDateToExtend(reference_id)

            figures = work_out(
                list_name,
                int(security.amount),
                interest_rate,
                commission_rate,
                extension_period,
                unit,
                tds_flag,
            )
            new_due = add_to_date(security.due_date, extension_period, unit)
            if list_name is ReportList.DEPOSITS:
                check_within_range(new_due)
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
                    interest_amount=figures.interest,
                    commission_amount=figures.commission,
                    tds_amount=figures.tds,
                    chq_amount=figures.chq,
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
        return GenerateReportDTO(
            mode=mode, list_name=list_name, records=records, actor=ReportActor.FORM
        )
