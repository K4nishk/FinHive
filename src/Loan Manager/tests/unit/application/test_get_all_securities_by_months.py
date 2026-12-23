"""Unit tests for the ByMonth set-membership predicate in GetAllSecurities.

Exercises loan_manager.application.use_cases.securities.get_securities.GetAllSecurities
directly against a fake unit of work — no DB required — so the predicate
itself (not a re-implementation of it) is under test.
"""
from __future__ import annotations

from datetime import date, datetime

import pytest
from loan_manager.application.dtos.security_dto import SecurityFilterDTO
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus

_reference_counter = 0


def _make_security(name: str, due_date, status=SecurityStatus.ACTIVE) -> Security:
    global _reference_counter
    _reference_counter += 1
    now = datetime(2026, 1, 1)
    return Security(
        id=None,
        reference_id=ReferenceId(f"2026_01_{_reference_counter:03d}"),
        borrower_name=name,
        borrower_group="bg1",
        depositor_name="d1",
        depositor_group="dg1",
        amount=Money(10000),
        giving_date=date(2026, 1, 1),
        due_period=None,
        due_date=due_date,
        status=status,
        is_active=True,
        created_at=now,
        updated_at=now,
    )


class _FakeSecurityRepo:
    def __init__(self, securities: list[Security]) -> None:
        self._securities = securities

    def get_all_active(self, filters=None) -> list[Security]:
        return list(self._securities)


class _FakeUnitOfWork:
    def __init__(self, securities: list[Security]) -> None:
        self.securities = _FakeSecurityRepo(securities)

    def __enter__(self) -> "_FakeUnitOfWork":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


# A FixedClock, not date.today(): these tests pin "current year" so a run
# straddling a real year boundary (process starts Dec 31, asserts Jan 1)
# can't flake. GetAllSecurities below is always given this same clock, so its
# year-scoping matches the fixture's notion of "current year" regardless of
# the wall clock.
_TEST_CLOCK = FixedClock(date(2026, 6, 1))
CURRENT_YEAR = _TEST_CLOCK.today().year


@pytest.fixture
def sample_securities() -> list[Security]:
    return [
        _make_security("march_due", date(CURRENT_YEAR, 3, 10)),
        _make_security("july_due", date(CURRENT_YEAR, 7, 20)),
        _make_security("june_due", date(CURRENT_YEAR, 6, 5)),
        _make_security(
            "overdue_march", date(CURRENT_YEAR, 3, 1), status=SecurityStatus.OVERDUE
        ),
        _make_security("no_due_date", None),
        _make_security("prior_year_march", date(CURRENT_YEAR - 1, 3, 10)),
    ]


def _names(securities) -> set[str]:
    return {security.borrower_name for security in securities}


class TestByMonthsSetMembership:
    def test_single_month_matches_only_that_month(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        result = uc.execute(SecurityFilterDTO(by_months=[6]))
        assert _names(result) == {"june_due"}

    def test_multiple_months_returns_union(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        result = uc.execute(SecurityFilterDTO(by_months=[3, 7]))
        assert _names(result) == {"march_due", "july_due", "overdue_march"}

    def test_month_not_selected_is_excluded(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        result = uc.execute(SecurityFilterDTO(by_months=[3, 7]))
        assert "june_due" not in _names(result)

    def test_excludes_records_with_no_due_date(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        result = uc.execute(SecurityFilterDTO(by_months=[3, 6, 7]))
        assert "no_due_date" not in _names(result)

    def test_scopes_to_current_calendar_year(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        result = uc.execute(SecurityFilterDTO(by_months=[3]))
        assert "prior_year_march" not in _names(result)

    def test_includes_overdue_records_matching_selection(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        result = uc.execute(SecurityFilterDTO(by_months=[3]))
        assert "overdue_march" in _names(result)

    def test_empty_selection_behaves_as_no_filter(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        no_filter_result = uc.execute(SecurityFilterDTO())
        empty_selection_result = uc.execute(SecurityFilterDTO(by_months=[]))
        assert _names(empty_selection_result) == _names(no_filter_result)
        # Select-none must not behave as select-all restricted to due-date
        # presence only — it must be identical to "no filter at all",
        # which includes the no-due-date record.
        assert "no_due_date" in _names(empty_selection_result)

    def test_none_selection_behaves_as_no_filter(self, sample_securities):
        uc = GetAllSecurities(lambda: _FakeUnitOfWork(sample_securities), clock=_TEST_CLOCK)
        result = uc.execute(SecurityFilterDTO(by_months=None))
        assert _names(result) == _names(sample_securities)

    def test_rejects_month_outside_1_to_12(self):
        with pytest.raises(ValueError):
            SecurityFilterDTO(by_months=[0])
        with pytest.raises(ValueError):
            SecurityFilterDTO(by_months=[13])


class TestByMonthsUsesInjectedClockYear:
    def test_scopes_to_injected_clock_year_not_wall_clock(self):
        """KCH-233: the by_months year-scoping reads the injected Clock's
        year, not date.today().year. This test's own clock (2020) and
        CURRENT_YEAR (2026, this module's pinned test year -- itself
        independent of the real wall clock) are different, so a GetAllSecurities
        that ignored its injected clock and fell back to the real system
        date would return neither "clock_year" (2020) nor -- except by the
        year-2026 coincidence this test does not rely on -- "wall_clock_year"
        (2026), and the assertion below would fail either way.
        """
        securities = [
            _make_security("clock_year", date(2020, 3, 10)),
            _make_security("wall_clock_year", date(CURRENT_YEAR, 3, 10)),
        ]
        uc = GetAllSecurities(
            lambda: _FakeUnitOfWork(securities), clock=FixedClock(date(2020, 6, 1))
        )
        result = uc.execute(SecurityFilterDTO(by_months=[3]))
        assert _names(result) == {"clock_year"}
