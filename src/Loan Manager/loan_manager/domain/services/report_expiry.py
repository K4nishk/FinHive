"""When a report deletes itself (wave 4, lane DEL; decisions Q121, Q122).

Each status has its own clock, counted from the moment the report entered it:

- pending: 3 calendar months from creation (a Modify does not reset it);
- rejected (stored `Declined`): 7 days from the rejection;
- approved: 6 calendar months from the approval;
- reverted: 6 calendar months from the revert.

A calendar month keeps the day of the month and clamps to the month's end: 31 Aug + 6 months is
28 Feb (29 in a leap year). Months and days are counted on the ledger's own calendar, India's
(Asia/Kolkata): a decision at 02:00 IST on 1 Mar is still 28 Feb in UTC, and must expire on
1 Sep, not 28 Aug (lane DEL fix cycle, N3). The moments going in and out are timezone-aware; the
repository stores them as UTC without the zone.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from dateutil.relativedelta import relativedelta

from loan_manager.domain.value_objects.status import ReportStatus

# India has no daylight saving, so this fixed offset is Asia/Kolkata exactly, and it needs no
# time-zone database (Windows ships none; `llm_router.IST` does the same).
LEDGER_ZONE = timezone(timedelta(hours=5, minutes=30), "IST")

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
    """The moment (UTC) a report that entered `status` at `start` is deleted, counted in whole
    calendar months or days on the ledger's calendar (IST)."""
    if start.tzinfo is None:
        raise ValueError("an expiry is counted from a timezone-aware moment")
    return (start.astimezone(LEDGER_ZONE) + _LIFE[status]).astimezone(timezone.utc)
