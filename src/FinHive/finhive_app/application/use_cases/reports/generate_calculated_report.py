"""Generate a pending report from a calculation (wave 3, lane W-C; R5.4, KCH-122, KCH-125).

The API sends WHICH securities and the rates; the amounts, names and dates are worked out here from
the ledger with `CalculateInterest`, never taken from the caller. A client that posts its own
interest figure cannot get it into a report an owner then approves.
"""

from __future__ import annotations

from collections.abc import Callable

from finhive_app.application.dtos.calculation_dto import CalculationRequestDTO
from finhive_app.application.dtos.report_dto import GenerateReportDTO, ReportDTO, ReportRecordDTO
from finhive_app.application.dtos.security_dto import SecurityFilterDTO
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.use_cases.reports.calculate_interest import CalculateInterest
from finhive_app.application.use_cases.reports.generate_report import GenerateReport
from finhive_app.application.use_cases.reports.report_errors import UnknownSecuritiesError
from finhive_app.domain.value_objects.status import ReportActor


class GenerateCalculatedReport:
    def __init__(
        self, uow_factory: Callable, event_bus: EventBus, clock: Clock | None = None
    ) -> None:
        self._calculate = CalculateInterest(uow_factory)
        self._generate = GenerateReport(uow_factory, event_bus, clock)  # sets the expiry

    def execute(
        self, request: CalculationRequestDTO, actor: ReportActor = ReportActor.FORM
    ) -> ReportDTO:
        """`request.reference_ids` names the securities. Raises `UnknownSecuritiesError` when one is
        missing or inactive, and `ValueError` when none is named."""
        wanted = request.reference_ids or []
        if not wanted or len(set(wanted)) != len(wanted):
            raise ValueError("Name each security once.")
        result = self._calculate.execute(
            request.model_copy(update={"filters": SecurityFilterDTO()})
        )
        if {line.reference_id for line in result.lines} != set(wanted):
            raise UnknownSecuritiesError
        records = [
            ReportRecordDTO(
                id=None,
                report_id="",
                reference_id=line.reference_id,
                borrower_name=line.borrower_name,
                depositor_name=line.depositor_name,
                depositor_group=line.depositor_group,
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
                borrower_group=line.borrower_group,
                due_period=line.due_period,
            )
            for line in result.lines
        ]
        return self._generate.execute(
            GenerateReportDTO(
                mode=result.mode, list_name=request.list_name, records=records, actor=actor
            )
        )
