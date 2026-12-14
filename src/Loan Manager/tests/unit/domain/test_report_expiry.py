"""Wave 4, lane DEL: when a report deletes itself (Q121, Q122). Pure: no ledger, no clock."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pytest
from loan_manager.application.interfaces.clock import FixedClock, SystemClock
from loan_manager.domain.services.report_expiry import expires_at_for
from loan_manager.domain.value_objects.status import ReportStatus

UTC = timezone.utc
AT = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)


def test_a_pending_report_lives_three_calendar_months_from_creation():
    assert expires_at_for(ReportStatus.PENDING, AT) == datetime(2027, 3, 14, 9, 30, tzinfo=UTC)


def test_a_rejected_report_lives_seven_days_from_the_rejection():
    assert expires_at_for(ReportStatus.DECLINED, AT) == datetime(2026, 12, 21, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize("status", [ReportStatus.APPROVED, ReportStatus.REVERTED])
def test_an_approved_or_reverted_report_lives_six_calendar_months_from_the_decision(status):
    assert expires_at_for(status, AT) == datetime(2027, 6, 14, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "status", "expected"),
    [
        (date(2026, 8, 31), ReportStatus.APPROVED, date(2027, 2, 28)),  # not a leap year
        (date(2027, 8, 31), ReportStatus.APPROVED, date(2028, 2, 29)),  # a leap year
        (date(2026, 11, 30), ReportStatus.PENDING, date(2027, 2, 28)),
        (date(2026, 3, 31), ReportStatus.REVERTED, date(2026, 9, 30)),
        (date(2026, 12, 31), ReportStatus.PENDING, date(2027, 3, 31)),  # no clamp needed
    ],
)
def test_a_calendar_month_clamps_to_the_end_of_a_shorter_month(start, status, expected):
    moment = datetime.combine(start, time(23, 59), tzinfo=UTC)
    assert expires_at_for(status, moment) == datetime.combine(expected, time(23, 59), tzinfo=UTC)


def test_seven_days_is_seven_days_across_a_month_end():
    start = datetime(2027, 2, 25, 0, 0, tzinfo=UTC)
    assert expires_at_for(ReportStatus.DECLINED, start) - start == timedelta(days=7)


def test_a_moment_without_a_zone_is_refused():
    with pytest.raises(ValueError, match="timezone-aware"):
        expires_at_for(ReportStatus.PENDING, datetime(2026, 12, 14, 9, 30))


def test_the_system_clock_gives_now_in_utc_with_the_zone():
    before = datetime.now(UTC)
    now = SystemClock().now()
    assert now.tzinfo is not None and now.utcoffset() == timedelta(0)
    assert before <= now <= datetime.now(UTC)


def test_a_fixed_clock_gives_the_moment_it_was_given_else_midnight_utc_of_its_day():
    assert FixedClock(date(2026, 12, 14), now=AT).now() == AT
    assert FixedClock(date(2026, 12, 14)).now() == datetime(2026, 12, 14, tzinfo=UTC)
