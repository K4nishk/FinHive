"""Date arithmetic for the security write use cases (wave 3, lane W-L).

A sum that leaves the calendar (a security near year 9999 and a long extension) raises
`OverflowError` or `ValueError` from the standard library. The write routes answer that with a
422 (`DateOutOfRange`), never a 500.
"""

from __future__ import annotations

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from loan_manager.application.security_errors import DateOutOfRange
from loan_manager.domain.value_objects.status import ExtensionPeriodUnit

LAST_DATE = date(2200, 12, 31)


def add_months(start: date, months: int) -> date:
    try:
        return start + relativedelta(months=months)
    except (OverflowError, ValueError):
        raise DateOutOfRange() from None


def check_within_range(new_date: date) -> date:
    """A date the rules made is held to the bound a typed one has (`LAST_DATE`), or the row
    could not be imported or edited again."""
    if new_date > LAST_DATE:
        raise DateOutOfRange()
    return new_date


def add_to_date(start: date, amount: int, unit: ExtensionPeriodUnit) -> date:
    if unit == ExtensionPeriodUnit.MONTHS:
        return add_months(start, amount)
    try:
        return start + timedelta(days=amount)
    except (OverflowError, ValueError):
        raise DateOutOfRange() from None
