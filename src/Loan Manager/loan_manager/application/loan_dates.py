"""Date arithmetic for the loan write use cases (wave 3, lane W-L).

A sum that leaves the calendar (a loan near year 9999 and a long extension) raises
`OverflowError` or `ValueError` from the standard library. The write routes answer that with a
422 (`DateOutOfRange`), never a 500.
"""

from __future__ import annotations

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from loan_manager.application.loan_errors import DateOutOfRange
from loan_manager.domain.value_objects.status import ExtensionPeriodUnit


def add_months(start: date, months: int) -> date:
    try:
        return start + relativedelta(months=months)
    except (OverflowError, ValueError):
        raise DateOutOfRange() from None


def add_to_date(start: date, amount: int, unit: ExtensionPeriodUnit) -> date:
    if unit == ExtensionPeriodUnit.MONTHS:
        return add_months(start, amount)
    try:
        return start + timedelta(days=amount)
    except (OverflowError, ValueError):
        raise DateOutOfRange() from None
