"""#83: a new loan never overwrites another loan that took its reference id first.

Two writers each read the ledger, mint the same next reference id, and save.
The slower one used to UPDATE the faster one's loan with its own details. Each
test builds the race on a real file-backed SQLite ledger with two engines (two
connections), exactly as the app does, and names the property it guards.
"""
from __future__ import annotations

from datetime import date

import pytest
from loan_manager.application.dtos.loan_dto import LoanCreateDTO
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
from loan_manager.application.use_cases.data.import_loans import ImportLoans
from loan_manager.application.use_cases.loans.create_loan import CreateLoan
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.infrastructure.csv.import_service import CsvImportService
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from sqlalchemy.orm import sessionmaker

TODAY = date(2026, 1, 20)


@pytest.fixture
def two_writers(tmp_path):
    """Two units-of-work factories on one ledger file, one connection each."""
    path = tmp_path / "ledger.db"
    engine_a, engine_b = create_sqlite_engine(path), create_sqlite_engine(path)
    Base.metadata.create_all(engine_a)
    make_a = sessionmaker(bind=engine_a, expire_on_commit=False)
    make_b = sessionmaker(bind=engine_b, expire_on_commit=False)
    try:
        yield (
            lambda: SqlAlchemyUnitOfWork(make_a()),
            lambda: SqlAlchemyUnitOfWork(make_b()),
        )
    finally:
        engine_a.dispose()
        engine_b.dispose()


def _dto(name: str, amount: int) -> LoanCreateDTO:
    return LoanCreateDTO(
        borrower_name=name, borrower_group="g", depositor_name="d", amount=amount,
        giving_date=date(2026, 1, 5), due_date=date(2026, 4, 5),
    )


def _create(factory) -> CreateLoan:
    return CreateLoan(factory, ReferenceIdService(), EventBus(), FixedClock(TODAY))


def _after_first_read(factory, rival):
    """A factory whose units of work run `rival()` right after their first
    `loans.get_by_reference_id` -- the read that finds an id free, before
    anything is written. That is the window #83 describes."""

    class Raced(SqlAlchemyUnitOfWork):
        def __init__(self, session):
            super().__init__(session)
            real, fired = self.loans.get_by_reference_id, []

            def get_by_reference_id(ref_id):
                found = real(ref_id)
                if not fired:
                    fired.append(1)
                    rival()
                return found

            self.loans.get_by_reference_id = get_by_reference_id

    def make():
        base = factory()
        return Raced(base.session)

    return make


def _ledger(factory) -> dict[str, tuple[str, int]]:
    with factory() as uow:
        return {
            str(loan.reference_id): (loan.borrower_name, int(loan.amount))
            for loan in uow.loans.get_all_active()
        }


def test_two_writers_minting_the_same_reference_id_both_keep_their_loan(two_writers):
    factory_a, factory_b = two_writers
    winner = lambda: _create(factory_b).execute(_dto("winner", 111))  # noqa: E731
    loser = _create(_after_first_read(factory_a, winner)).execute(_dto("loser", 222))

    assert _ledger(factory_a) == {
        "2026_01_001": ("winner", 111),
        "2026_01_002": ("loser", 222),
    }
    assert loser.reference_id == "2026_01_002"


def test_the_loser_of_a_race_moves_the_month_counter_past_its_final_id(two_writers):
    factory_a, factory_b = two_writers
    winner = lambda: _create(factory_b).execute(_dto("winner", 111))  # noqa: E731
    _create(_after_first_read(factory_a, winner)).execute(_dto("loser", 222))

    with factory_a() as uow:
        assert uow.loan_meta.get_last_order("2026_01") == 2
    third = _create(factory_a).execute(_dto("third", 333))
    assert third.reference_id == "2026_01_003"


def test_an_import_row_that_turns_new_to_taken_never_replaces_the_taker(two_writers):
    """The row named `2026_01_001` was new when the import read the ledger.
    Another writer then commits a loan under that id. The import must fail
    whole and leave that loan alone: only an owner-approved overwrite of a
    loan that existed at the read may replace one."""
    factory_a, factory_b = two_writers
    taker = lambda: _create(factory_b).execute(_dto("taker", 111))  # noqa: E731
    importer = ImportLoans(
        _after_first_read(factory_a, taker), CsvImportService(), clock=FixedClock(TODAY)
    )
    result = importer.commit(SpreadsheetSource(
        "in.csv", b"borrower_name,amount,reference_id\nimported,222,2026_01_001\n",
    ))

    assert _ledger(factory_a) == {"2026_01_001": ("taker", 111)}
    assert result.rolled_back is True
    assert (result.inserted, result.updated) == (0, 0)


def test_an_approved_overwrite_replaces_exactly_the_named_loan(two_writers):
    factory_a, _ = two_writers
    seed = ImportLoans(factory_a, CsvImportService(), clock=FixedClock(TODAY))
    seed.commit(SpreadsheetSource(
        "seed.csv",
        b"borrower_name,amount,reference_id\none,100,2026_01_001\ntwo,200,2026_01_002\n",
    ))
    with factory_a() as uow:
        original_id = uow.loans.get_by_reference_id("2026_01_001").id

    result = seed.commit(SpreadsheetSource(
        "again.csv", b"borrower_name,amount,reference_id\nrewritten,999,2026_01_001\n",
    ), overwrite_existing=True)

    assert (result.inserted, result.updated) == (0, 1)
    assert _ledger(factory_a) == {
        "2026_01_001": ("rewritten", 999),
        "2026_01_002": ("two", 200),
    }
    with factory_a() as uow:
        assert uow.loans.get_by_reference_id("2026_01_001").id == original_id


def test_a_plain_import_never_replaces_a_loan_when_overwrite_is_off(two_writers):
    factory_a, _ = two_writers
    importer = ImportLoans(factory_a, CsvImportService(), clock=FixedClock(TODAY))
    importer.commit(SpreadsheetSource(
        "seed.csv", b"borrower_name,amount,reference_id\none,100,2026_01_001\n",
    ))
    result = importer.commit(SpreadsheetSource(
        "again.csv", b"borrower_name,amount,reference_id\nrewritten,999,2026_01_001\n",
    ), overwrite_existing=False)

    assert (result.inserted, result.updated, result.skipped) == (0, 0, 1)
    assert _ledger(factory_a) == {"2026_01_001": ("one", 100)}
