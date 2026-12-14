"""When a report deletes itself (wave 4, lane DEL; decisions Q121, Q122).

Each status has its own clock, counted from the moment the report entered it:

- pending: 3 calendar months from creation (a Modify does not reset it);
- rejected (stored `Declined`): 7 days from the rejection;
- approved: 6 calendar months from the approval;
- reverted: 6 calendar months from the revert.

A calendar month keeps the day of the month and clamps to the month's end: 31 Aug + 6 months is
28 Feb (29 in a leap year). Every moment here is timezone-aware UTC; the repository stores it
without the zone.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from dateutil.relativedelta import relativedelta

from loan_manager.domain.value_objects.status import ReportStatus

PENDING_LIFE = relativedelta(months=3)
REJECTED_LIFE = timedelta(days=7)
DECIDED_LIFE = relativedelta(months=6)

_LIFE: dict[ReportStatus, relativedelta | timedelta] = {
    ReportStatus.PENDING: PENDING_LIFE,
    ReportStatus.DECLINED: REJECTED_LIFE,
    ReportStatus.APPROVED: DECIDED_LIFE,
    ReportStatus.REVERTED: DECIDED_LIFE,
}


def expires_at_for(status: ReportStatus, start: datetime) -> datetime:
    """The moment a report that entered `status` at `start` is deleted."""
    if start.tzinfo is None:
        raise ValueError("an expiry is counted from a timezone-aware moment")
    return start + _LIFE[status]
