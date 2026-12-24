"""GET /api/portfolio/summary: the portfolio's totals (ARD 2.1.0 section 2, KCH-119).

Every role that can sign in may read it (decision Q8: owner, bookkeeper, viewer). The totals
come from the `GetPortfolioSummary` use case, which sums decrypted rows in the application
layer, never in SQL. This route parses the query and maps the DTO.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from finhive_app.api.deps import ContainerDep, PrincipalDep
from finhive_app.api.models.common import Problem
from finhive_app.api.models.securities import SecurityDate
from finhive_app.application.dtos.portfolio_dto import PortfolioSummaryDTO, SummaryPeriod
from finhive_app.application.use_cases.portfolio.get_portfolio_summary import (
    GetPortfolioSummary,
)

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])


class PortfolioSummaryResponse(BaseModel):
    """Amounts are decimal strings ("12500.00"), never floats."""

    as_of: date
    period: SummaryPeriod
    period_start: date
    period_end: date
    total_outstanding: Decimal
    active_count: int
    borrower_count: int
    overdue_amount: Decimal
    overdue_count: int
    oldest_overdue_days: int | None
    due_this_period: Decimal
    maturing_count: int

    @classmethod
    def from_dto(cls, dto: PortfolioSummaryDTO) -> PortfolioSummaryResponse:
        return cls(**dto.model_dump())


@router.get(
    "/summary",
    response_model=PortfolioSummaryResponse,
    responses={401: {"model": Problem, "description": "Not signed in"}},
)
def read_portfolio_summary(
    principal: PrincipalDep,
    container: ContainerDep,
    period: Annotated[SummaryPeriod, Query()] = "month",
    as_of: Annotated[SecurityDate | None, Query()] = None,
) -> PortfolioSummaryResponse:
    use_case = GetPortfolioSummary(container.get_uow, container.clock)
    return PortfolioSummaryResponse.from_dto(use_case.execute(period=period, as_of=as_of))
