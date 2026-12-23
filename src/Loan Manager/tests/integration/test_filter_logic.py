"""Filter logic integration tests using sample data."""
from datetime import date, datetime

import pytest
from loan_manager.application.dtos.security_dto import SecurityFilterDTO
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.repositories.sqlalchemy_security_repo import (
    SqlAlchemySecurityRepository,
)

from tests.fixtures.sample_data import SAMPLE_SECURITIES

# All sample securities' due_dates fall in 2026 (see fixtures/sample_data.py).
SAMPLE_DATA_YEAR = date(2026, 6, 1)


def _create_sample_securities(db_session):
    """Insert all 15 sample securities into the DB."""
    repo = SqlAlchemySecurityRepository(db_session)
    now = datetime.now()
    for i, data in enumerate(SAMPLE_SECURITIES, start=1):
        security = Security(
            id=None,
            reference_id=ReferenceId(f"2026_{data['giving_date'].month:02d}_{i:03d}"),
            borrower_name=data["borrower_name"],
            borrower_group=data["borrower_group"],
            depositor_name=data["depositor_name"],
            depositor_group=data.get("depositor_group"),
            amount=Money(data["amount"]),
            giving_date=data["giving_date"],
            due_period=None,
            due_date=data.get("due_date"),
            status=SecurityStatus.ACTIVE,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        repo.add(security)
    db_session.commit()
    return repo


class TestFilterByBorrowerGroup:
    def test_borrower_group_bg3_returns_2(self, db_session):
        """bg3 contains b3 and b4."""
        repo = _create_sample_securities(db_session)
        results = repo.get_all_active({"borrower_group": "bg3"})
        names = [r.borrower_name for r in results]
        assert sorted(names) == ["b3", "b4"]

    def test_borrower_group_bg1_returns_2(self, db_session):
        """bg1 contains b1 and b9."""
        repo = _create_sample_securities(db_session)
        results = repo.get_all_active({"borrower_group": "bg1"})
        names = [r.borrower_name for r in results]
        assert sorted(names) == ["b1", "b9"]

    def test_borrower_group_bg1_does_not_match_bg13(self, db_session):
        """KCH-229 regression: the old `ilike(f"%{value}%")` filter matched
        `bg13` when searching for `bg1` -- a real substring over-match bug,
        confirmed on this repo before the blind-index equality fix. The
        `_bidx` filter is exact match, so a `bg13` row must never appear in
        a `bg1` search result.
        """
        repo = SqlAlchemySecurityRepository(db_session)
        now = datetime.now()
        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_09_001"),
            borrower_name="narrow_match",
            borrower_group="bg1",
            depositor_name="d1",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=date(2026, 4, 1),
            status=SecurityStatus.ACTIVE,
            is_active=True,
            created_at=now,
            updated_at=now,
        ))
        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_09_002"),
            borrower_name="should_not_match",
            borrower_group="bg13",
            depositor_name="d2",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=date(2026, 4, 1),
            status=SecurityStatus.ACTIVE,
            is_active=True,
            created_at=now,
            updated_at=now,
        ))
        db_session.commit()

        results = repo.get_all_active({"borrower_group": "bg1"})
        names = [r.borrower_name for r in results]
        assert names == ["narrow_match"]


class TestFilterByDepositorGroup:
    def test_depositor_group_dg3_returns_4(self, db_session):
        """dg3 contains b6, b7, b8, b9."""
        repo = _create_sample_securities(db_session)
        results = repo.get_all_active({"depositor_group": "dg3"})
        names = [r.borrower_name for r in results]
        assert sorted(names) == ["b6", "b7", "b8", "b9"]


def _get_all_securities_uc(db_session, clock=None) -> GetAllSecurities:
    return GetAllSecurities(lambda: SqlAlchemyUnitOfWork(db_session), clock=clock)


class TestByMonthFilter:
    def test_by_month_april_2026(self, db_session):
        """ByMonth April: b1 has due_date 2026-04-02."""
        _create_sample_securities(db_session)

        uc = _get_all_securities_uc(db_session, clock=FixedClock(SAMPLE_DATA_YEAR))
        result = uc.execute(SecurityFilterDTO(by_months=[4]))

        names = [security.borrower_name for security in result]
        assert names == ["b1"]

    def test_by_months_union_of_march_and_july(self, db_session):
        """Selecting March and July returns the union of both months' records."""
        _create_sample_securities(db_session)

        uc = _get_all_securities_uc(db_session, clock=FixedClock(SAMPLE_DATA_YEAR))
        result = uc.execute(SecurityFilterDTO(by_months=[3, 7]))

        # No sample security is due in March; July is due for b6, b7, b12,
        # b13, b14, b15.
        names = {security.borrower_name for security in result}
        assert names == {"b6", "b7", "b12", "b13", "b14", "b15"}

    def test_by_months_empty_selection_matches_no_filter(self, db_session):
        """Select-none must behave exactly like no filter, not select-all."""
        _create_sample_securities(db_session)

        uc = _get_all_securities_uc(db_session, clock=FixedClock(SAMPLE_DATA_YEAR))
        no_filter_result = uc.execute(SecurityFilterDTO())
        empty_selection_result = uc.execute(SecurityFilterDTO(by_months=[]))

        no_filter_names = {security.borrower_name for security in no_filter_result}
        empty_selection_names = {security.borrower_name for security in empty_selection_result}
        assert empty_selection_names == no_filter_names

    def test_by_month_year_scoping_uses_injected_clock_not_wall_clock(self, db_session):
        """KCH-233 regression: year-scoping must read the injected Clock,
        not date.today(). All sample securities are due in 2026 (see
        fixtures/sample_data.py); pinning the clock to 2027 must therefore
        return nothing for a month that has real 2026 matches (April, b1)
        -- an ignored clock would fall back to the real wall-clock year
        (2026) and return b1 instead of the empty list asserted here.
        """
        _create_sample_securities(db_session)

        uc = _get_all_securities_uc(db_session, clock=FixedClock(date(2027, 6, 1)))
        result = uc.execute(SecurityFilterDTO(by_months=[4]))

        assert result == []

    def test_by_month_excludes_no_due_date(self, db_session):
        """Securities with no due_date should be excluded by by_months filter."""
        repo = SqlAlchemySecurityRepository(db_session)
        now = datetime.now()

        # One security with due_date in April
        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_04_001"),
            borrower_name="with_due",
            borrower_group="bg1",
            depositor_name="d1",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=date(2026, 4, 15),
            status=SecurityStatus.ACTIVE,
            is_active=True,
            created_at=now,
            updated_at=now,
        ))

        # One security with no due_date
        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_04_002"),
            borrower_name="no_due",
            borrower_group="bg1",
            depositor_name="d2",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=None,
            status=SecurityStatus.OVERDUE,
            is_active=True,
            created_at=now,
            updated_at=now,
        ))
        db_session.commit()

        uc = _get_all_securities_uc(db_session)
        filtered = uc.execute(SecurityFilterDTO(by_months=[4]))
        assert len(filtered) == 1
        assert filtered[0].borrower_name == "with_due"

    def test_no_filter_includes_no_due_date(self, db_session):
        """Without by_months filter, securities with no due_date ARE included."""
        repo = SqlAlchemySecurityRepository(db_session)
        now = datetime.now()

        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_04_001"),
            borrower_name="with_due",
            borrower_group="bg1",
            depositor_name="d1",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=date(2026, 4, 15),
            status=SecurityStatus.ACTIVE,
            is_active=True,
            created_at=now,
            updated_at=now,
        ))
        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_04_002"),
            borrower_name="no_due",
            borrower_group="bg1",
            depositor_name="d2",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=None,
            status=SecurityStatus.OVERDUE,
            is_active=True,
            created_at=now,
            updated_at=now,
        ))
        db_session.commit()

        all_securities = repo.get_all_active()
        assert len(all_securities) == 2


class TestFilterExcludesPaidoff:
    def test_inactive_excluded(self, db_session):
        """Paidoff/inactive records should NOT appear in active queries."""
        repo = SqlAlchemySecurityRepository(db_session)
        now = datetime.now()

        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_04_001"),
            borrower_name="active",
            borrower_group="bg1",
            depositor_name="d1",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=date(2026, 4, 15),
            status=SecurityStatus.ACTIVE,
            is_active=True,
            created_at=now,
            updated_at=now,
        ))
        repo.add(Security(
            id=None,
            reference_id=ReferenceId("2026_04_002"),
            borrower_name="paidoff",
            borrower_group="bg1",
            depositor_name="d2",
            depositor_group="dg1",
            amount=Money(10000),
            giving_date=date(2026, 1, 1),
            due_period=None,
            due_date=date(2026, 4, 15),
            status=SecurityStatus.PAIDOFF,
            is_active=False,
            created_at=now,
            updated_at=now,
        ))
        db_session.commit()

        results = repo.get_all_active({"borrower_group": "bg1"})
        assert len(results) == 1
        assert results[0].borrower_name == "active"
