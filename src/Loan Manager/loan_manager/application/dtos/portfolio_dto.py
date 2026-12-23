"""The portfolio summary one screen (and one API route) shows: totals over decrypted rows."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

SummaryPeriod = Literal["month", "quarter", "year"]


class PortfolioSummaryDTO(BaseModel):
    """Money is `Decimal`, summed in the application layer (KCH-119, OQ-04), never in SQL.

    `total_outstanding` and `borrower_count` are the numbers the agent's
    `get_portfolio_summary` tool calls `total_exposure` and `borrower_count`: ACTIVE and
    OVERDUE securities, status derived at `as_of`, never the stored column.
    """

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
