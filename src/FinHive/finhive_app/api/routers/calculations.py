"""`POST /api/calculations`: the calculator (wave 3, lane W-C; API-05, R5.3).

Works out interest, commission, TDS and the cheque amount for the active securities a filter picks,
in Monthly, Daily or Both mode, with per-row overrides, through `CalculateInterest`. It writes
nothing. Any signed-in role may use it (it changes no state and shows only what the security reads
show); the report it feeds, `POST /api/reports`, needs a bookkeeper.
"""

from __future__ import annotations

from fastapi import APIRouter

from finhive_app.api.deps import ContainerDep, PrincipalDep
from finhive_app.api.models.calculations import (
    CalculationFilters,
    CalculationInputs,
    CalculationRequest,
    CalculationResponse,
    CalculationTotals,
    RowOverride,
)
from finhive_app.api.models.common import Problem
from finhive_app.application.dtos.calculation_dto import (
    CalculationRequestDTO,
    RowOverrideDTO,
)
from finhive_app.application.dtos.security_dto import SecurityFilterDTO
from finhive_app.application.use_cases.reports.calculate_interest import CalculateInterest

router = APIRouter(prefix="/api/calculations", tags=["calculations"])


def to_request_dto(
    body: CalculationInputs,
    rows: list[RowOverride],
    filters: CalculationFilters | None = None,
    reference_ids: list[str] | None = None,
) -> CalculationRequestDTO:
    f = filters or CalculationFilters()
    return CalculationRequestDTO(
        list_name=body.list_name,
        mode=body.calculation_mode,
        filters=SecurityFilterDTO(
            borrower_name=f.borrower_name,
            borrower_group=f.borrower_group,
            depositor_name=f.depositor_name,
            depositor_group=f.depositor_group,
            by_months=f.due_month or None,
        ),
        interest_rate=body.interest_rate,
        commission_rate=body.commission_rate,
        extension_period=body.extension_period,
        extension_period_unit=body.unit,
        tds_flag=body.tds_flag,
        overrides={
            row.reference_id: RowOverrideDTO(**row.model_dump(exclude={"reference_id"}))
            for row in rows
        },
        reference_ids=reference_ids,
    )


@router.post(
    "",
    response_model=CalculationResponse,
    responses={401: {"model": Problem, "description": "Not signed in"}},
)
def calculate(
    body: CalculationRequest, container: ContainerDep, principal: PrincipalDep
) -> CalculationResponse:
    """Calculate; nothing is stored."""
    result = CalculateInterest(container.get_uow).execute(
        to_request_dto(body, body.overrides, body.filters, body.reference_ids)
    )
    return CalculationResponse(
        mode=result.mode,
        lines=result.lines,
        totals=CalculationTotals(
            amount=result.total_amount,
            interest=result.total_interest,
            commission=result.total_commission,
            tds=result.total_tds,
        ),
    )
