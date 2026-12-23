"""GetPortfolioSummary: the portfolio's totals, computed over decrypted rows (KCH-119, OQ-04).

Amounts are encrypted at rest, so no SQL can sum them: the rows are read through the
repository (which decrypts), and every total is added up here with `Decimal`.

Definitions (the ARD names the fields, not their rules):

- exposed securities: status ACTIVE or OVERDUE at `as_of`, derived by `StatusEngine`. PENDING is
  not exposure yet. This is the agent tool's rule, so the two cannot disagree.
- `total_outstanding`: the sum of the exposed securities' amounts.
- `active_count`, `overdue_count`, `overdue_amount`: the ACTIVE and OVERDUE parts of it.
- `borrower_count`: distinct (borrower name, borrower group) pairs among the exposed securities.
- `oldest_overdue_days`: days from the earliest due date among OVERDUE securities to `as_of`;
  None when nothing is overdue. A security with no due date has no age and is skipped.
- `period`: month, quarter or year containing `as_of`. A quarter follows the Indian
  financial year (April to March), and a year is the financial year (decision Q4).
- `due_this_period`: the amount of ACTIVE securities whose due date is on or before the end of
  the period. `maturing_count`: how many ACTIVE securities fall due within 30 days of `as_of`.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

from loan_manager.application.dtos.portfolio_dto import PortfolioSummaryDTO, SummaryPeriod
from loan_manager.application.dtos.security_dto import SecurityDTO
from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.domain.services import security_ordering
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.status import SecurityStatus

MATURING_WINDOW_DAYS = 30


def period_bounds(period: SummaryPeriod, as_of: date) -> tuple[date, date]:
    """First and last day of the month, Indian-FY quarter or Indian financial year around
    `as_of`."""
    if period == "month":
        start = as_of.replace(day=1)
        end = as_of.replace(day=calendar.monthrange(as_of.year, as_of.month)[1])
        return start, end
    fy_start_year = as_of.year if as_of.month >= 4 else as_of.year - 1
    if period == "year":
        return date(fy_start_year, 4, 1), date(fy_start_year + 1, 3, 31)
    # quarter: Apr-Jun, Jul-Sep, Oct-Dec, Jan-Mar
    months_in = (as_of.month - 4) % 12
    first_month = 4 + (months_in // 3) * 3
    year = fy_start_year if first_month <= 12 else fy_start_year + 1
    month = first_month if first_month <= 12 else first_month - 12
    start = date(year, month, 1)
    last_month = month + 2
    end = date(year, last_month, calendar.monthrange(year, last_month)[1])
    return start, end


class GetPortfolioSummary:
    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._get_all_securities = GetAllSecurities(uow_factory, self._clock)

    def execute(
        self, period: SummaryPeriod = "month", as_of: date | None = None
    ) -> PortfolioSummaryDTO:
        today = as_of or self._clock.today()
        securities = self._get_all_securities.execute()

        active: list[SecurityDTO] = []
        overdue: list[SecurityDTO] = []
        for security in securities:
            status = StatusEngine.compute(security.giving_date, security.due_date, today)
            if status is SecurityStatus.ACTIVE:
                active.append(security)
            elif status is SecurityStatus.OVERDUE:
                overdue.append(security)

        exposed = active + overdue
        start, end = period_bounds(period, today)
        horizon = today + timedelta(days=MATURING_WINDOW_DAYS)
        overdue_ages = [
            (today - security.due_date).days for security in overdue if security.due_date
        ]
        zero = Decimal("0.00")

        return PortfolioSummaryDTO(
            as_of=today,
            period=period,
            period_start=start,
            period_end=end,
            total_outstanding=security_ordering.total_amount(exposed),
            active_count=len(active),
            borrower_count=len({(x.borrower_name, x.borrower_group) for x in exposed}),
            overdue_amount=security_ordering.total_amount(overdue) if overdue else zero,
            overdue_count=len(overdue),
            oldest_overdue_days=max(overdue_ages) if overdue_ages else None,
            due_this_period=security_ordering.total_amount(
                [x for x in active if x.due_date and x.due_date <= end]
            ),
            maturing_count=sum(1 for x in active if x.due_date and x.due_date <= horizon),
        )
