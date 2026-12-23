"""GetPortfolioSummary (KCH-119): totals over decrypted rows, summed with Decimal here."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.use_cases.portfolio.get_portfolio_summary import (
    GetPortfolioSummary,
    period_bounds,
)

from .agent.conftest import make_security, uow_factory_for

TODAY = date(2026, 6, 15)


def _summary(securities, **kwargs):
    return GetPortfolioSummary(uow_factory_for(securities), FixedClock(TODAY)).execute(**kwargs)


def _securities():
    return [
        make_security(borrower_name="a", borrower_group="g1", amount=10000,
                  giving_date=date(2026, 1, 1), due_date=date(2026, 6, 20)),  # active, 5 days
        make_security(borrower_name="a", borrower_group="g1", amount=5000,
                  giving_date=date(2026, 1, 1), due_date=date(2026, 8, 1)),  # active, later
        make_security(borrower_name="b", borrower_group="g2", amount=7000,
                  giving_date=date(2026, 1, 1), due_date=date(2026, 6, 5)),  # overdue 10 days
        make_security(borrower_name="c", borrower_group="g3", amount=2000,
                  giving_date=date(2026, 1, 1), due_date=date(2026, 3, 1)),  # overdue 106 days
        make_security(borrower_name="d", borrower_group="g4", amount=99999,
                  giving_date=date(2026, 7, 1), due_date=date(2026, 9, 1)),  # pending: excluded
    ]


def test_the_totals_cover_active_and_overdue_securities_and_leave_out_pending():
    s = _summary(_securities())
    assert s.total_outstanding == Decimal("24000.00")
    assert (s.active_count, s.overdue_count, s.borrower_count) == (2, 2, 3)
    assert s.overdue_amount == Decimal("9000.00")


def test_oldest_overdue_days_counts_from_the_earliest_due_date():
    assert _summary(_securities()).oldest_overdue_days == 106


def test_with_nothing_overdue_there_is_no_oldest_age_and_a_zero_amount():
    s = _summary([_securities()[0]])
    assert s.oldest_overdue_days is None
    assert s.overdue_amount == Decimal("0.00")


def test_due_this_period_sums_active_securities_due_by_the_period_end():
    assert _summary(_securities(), period="month").due_this_period == Decimal("10000.00")
    assert _summary(_securities(), period="quarter").due_this_period == Decimal("10000.00")
    assert _summary(_securities(), period="year").due_this_period == Decimal("15000.00")


def test_maturing_count_is_the_active_securities_due_within_thirty_days():
    assert _summary(_securities()).maturing_count == 1


def test_as_of_changes_the_status_of_every_security():
    s = _summary(_securities(), as_of=date(2026, 9, 1))
    assert (s.active_count, s.overdue_count) == (0, 5)
    assert s.as_of == date(2026, 9, 1)


@pytest.mark.parametrize(
    ("period", "as_of", "start", "end"),
    [
        ("month", date(2026, 2, 10), date(2026, 2, 1), date(2026, 2, 28)),
        ("quarter", date(2026, 4, 1), date(2026, 4, 1), date(2026, 6, 30)),
        ("quarter", date(2026, 2, 10), date(2026, 1, 1), date(2026, 3, 31)),
        ("quarter", date(2026, 12, 31), date(2026, 10, 1), date(2026, 12, 31)),
        ("year", date(2026, 3, 31), date(2025, 4, 1), date(2026, 3, 31)),
        ("year", date(2026, 4, 1), date(2026, 4, 1), date(2027, 3, 31)),
    ],
)
def test_periods_follow_the_indian_financial_year(period, as_of, start, end):
    assert period_bounds(period, as_of) == (start, end)
