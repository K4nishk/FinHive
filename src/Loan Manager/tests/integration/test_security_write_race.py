"""#83: a new security never overwrites another security that took its reference id first.

Two writers each read the ledger, mint the same next reference id, and save.
The slower one used to UPDATE the faster one's security with its own details. Each
test builds the race on a real file-backed SQLite ledger with two engines (two
connections), exactly as the app does, and names the property it guards.
"""
from __future__ import annotations

from datetime import date

import pytest
from loan_manager.application.dtos.security_dto import SecurityCreateDTO, SecurityUpdateDTO
from loan_manager.application.errors import LedgerBusyError
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.spreadsheet import ImportMessageCode, SpreadsheetSource
from loan_manager.application.use_cases.data.import_securities import ImportSecurities
from loan_manager.application.use_cases.securities.create_security import CreateSecurity
from loan_manager.application.use_cases.securities.delete_security import DeleteSecurity
from loan_manager.application.use_cases.securities.update_security import UpdateSecurity
from loan_manager.domain.repositories.security_repository import SecurityNotFoundError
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


def _dto(name: str, amount: int) -> SecurityCreateDTO:
    return SecurityCreateDTO(
        borrower_name=name, borrower_group="g", depositor_name="d", amount=amount,
        giving_date=date(2026, 1, 5), due_date=date(2026, 4, 5),
    )


def _create(factory) -> CreateSecurity:
    return CreateSecurity(factory, ReferenceIdService(), EventBus(), FixedClock(TODAY))


def _stage(factory, dto: SecurityCreateDTO):
    """`CreateSecurity.stage` on its own unit of work, the way `ApproveReport` creates a security: no
    write lock of its own. (`CreateSecurity.execute` takes the lock, so a rival could not commit in
    its window at all; the unique index still has to decide the races that remain.)"""
    with factory() as uow:
        saved = _create(factory).stage(uow, dto)
        uow.commit()
    return saved


def _after_first_read(factory, rival):
    """A factory whose units of work run `rival()` right after their first
    `securities.get_by_reference_id` -- the read that finds an id free, before
    anything is written. That is the window #83 describes."""

    class Raced(SqlAlchemyUnitOfWork):
        def __init__(self, session):
            super().__init__(session)
            real, fired = self.securities.get_by_reference_id, []

            def get_by_reference_id(ref_id):
                found = real(ref_id)
                if not fired:
                    fired.append(1)
                    rival()
                return found

            self.securities.get_by_reference_id = get_by_reference_id

    def make():
        base = factory()
        return Raced(base.session)

    return make


def _ledger(factory) -> dict[str, tuple[str, int]]:
    with factory() as uow:
        return {
            str(security.reference_id): (security.borrower_name, int(security.amount))
            for security in uow.securities.get_all_active()
        }


def test_two_writers_minting_the_same_reference_id_both_keep_their_security(two_writers):
    factory_a, factory_b = two_writers
    winner = lambda: _create(factory_b).execute(_dto("winner", 111))  # noqa: E731
    loser = _stage(_after_first_read(factory_a, winner), _dto("loser", 222))

    assert _ledger(factory_a) == {
        "2026_01_001": ("winner", 111),
        "2026_01_002": ("loser", 222),
    }
    assert str(loser.reference_id) == "2026_01_002"


def test_the_loser_of_a_race_moves_the_month_counter_past_its_final_id(two_writers):
    factory_a, factory_b = two_writers
    winner = lambda: _create(factory_b).execute(_dto("winner", 111))  # noqa: E731
    _stage(_after_first_read(factory_a, winner), _dto("loser", 222))

    with factory_a() as uow:
        assert uow.security_meta.get_last_order("2026_01") == 2
    third = _create(factory_a).execute(_dto("third", 333))
    assert third.reference_id == "2026_01_003"


def _blocked_rival(factory):
    """A rival that tries to create a security, and what became of it. The import commit holds the
    write lock from its first read to its commit (wave 3, W-I), so a rival cannot commit in that
    window at all: it is refused (`database is locked`), never let in to take an id."""
    outcome: list[str] = []

    def rival() -> None:
        try:
            _create(factory).execute(_dto("taker", 111))
            outcome.append("committed")
        except LedgerBusyError:
            outcome.append("blocked")

    return rival, outcome


def test_an_import_commit_holds_the_ledger_so_no_rival_takes_an_id_in_its_window(two_writers):
    """The row named `2026_01_001` was new when the import read the ledger. A rival writer tries
    to commit a security under that id right then. The lock turns it away, so the import's security is
    the one that holds the id and nothing is replaced; the rival's next try gets the next id."""
    factory_a, factory_b = two_writers
    rival, outcome = _blocked_rival(factory_b)
    importer = ImportSecurities(
        _after_first_read(factory_a, rival), CsvImportService(), clock=FixedClock(TODAY)
    )
    result = importer.commit(SpreadsheetSource(
        "in.csv", b"borrower_name,amount,reference_id\nimported,222,2026_01_001\n",
    ))

    assert outcome == ["blocked"]
    assert (result.inserted, result.updated, result.rolled_back) == (1, 0, False)
    assert _ledger(factory_a) == {"2026_01_001": ("imported", 222)}
    _create(factory_b).execute(_dto("taker", 111))
    assert _ledger(factory_a)["2026_01_001"] == ("imported", 222)
    assert len(_ledger(factory_a)) == 2


def test_an_approved_overwrite_replaces_exactly_the_named_security(two_writers):
    factory_a, _ = two_writers
    seed = ImportSecurities(factory_a, CsvImportService(), clock=FixedClock(TODAY))
    seed.commit(SpreadsheetSource(
        "seed.csv",
        b"borrower_name,amount,reference_id\none,100,2026_01_001\ntwo,200,2026_01_002\n",
    ))
    with factory_a() as uow:
        original_id = uow.securities.get_by_reference_id("2026_01_001").id

    again = SpreadsheetSource(
        "again.csv", b"borrower_name,amount,reference_id\nrewritten,999,2026_01_001\n",
    )
    preview = seed.preview(again)
    assert preview.overwrite_ids == {"2026_01_001": original_id}
    result = seed.commit(again, approved_overwrites=preview.overwrite_ids)

    assert (result.inserted, result.updated) == (0, 1)
    assert _ledger(factory_a) == {
        "2026_01_001": ("rewritten", 999),
        "2026_01_002": ("two", 200),
    }
    with factory_a() as uow:
        assert uow.securities.get_by_reference_id("2026_01_001").id == original_id


def test_a_plain_import_never_replaces_a_security_when_overwrite_is_off(two_writers):
    factory_a, _ = two_writers
    importer = ImportSecurities(factory_a, CsvImportService(), clock=FixedClock(TODAY))
    importer.commit(SpreadsheetSource(
        "seed.csv", b"borrower_name,amount,reference_id\none,100,2026_01_001\n",
    ))
    result = importer.commit(SpreadsheetSource(
        "again.csv", b"borrower_name,amount,reference_id\nrewritten,999,2026_01_001\n",
    ), overwrite_existing=False)

    assert (result.inserted, result.updated, result.skipped) == (0, 0, 1)
    assert _ledger(factory_a) == {"2026_01_001": ("one", 100)}


# --- the import changes only what the owner saw in the preview (#83 review B1) ---

_HEAD = b"borrower_name,amount,reference_id\n"


def _import_uc(factory) -> ImportSecurities:
    return ImportSecurities(factory, CsvImportService(), clock=FixedClock(TODAY))


def test_a_security_created_after_the_preview_is_never_replaced_by_the_commit(two_writers):
    """The preview called 2026_01_001 new. While the dialog was open another
    writer created a security under it. Import must refuse, not overwrite."""
    factory_a, factory_b = two_writers
    source = SpreadsheetSource("in.csv", _HEAD + b"imported,222,2026_01_001\n")
    preview = _import_uc(factory_a).preview(source)
    assert (preview.total_new, preview.total_overwrite, preview.overwrite_ids) == (1, 0, {})
    _create(factory_b).execute(_dto("api-security", 111))

    result = _import_uc(factory_a).commit(source, approved_overwrites=preview.overwrite_ids)

    assert _ledger(factory_a) == {"2026_01_001": ("api-security", 111)}
    assert result.rolled_back is True
    assert (result.inserted, result.updated) == (0, 0)
    assert result.error_items[0].code is ImportMessageCode.LEDGER_CHANGED
    assert "preview" in result.errors[0]


def test_a_multi_row_commit_is_not_interrupted_by_a_rival_writer(two_writers):
    """Row 2's id was free for the preview. A rival tries to take it after the commit's first
    read; the lock refuses the rival, so both rows land. (A clash that slips in BEFORE the
    commit starts is `test_a_security_created_after_the_preview_is_never_replaced_by_the_commit`.)"""
    factory_a, factory_b = two_writers
    source = SpreadsheetSource(
        "in.csv", _HEAD + b"row1,555,2026_01_005\nimported,222,2026_01_001\n"
    )
    preview = _import_uc(factory_a).preview(source)
    assert preview.overwrite_ids == {}
    rival, outcome = _blocked_rival(factory_b)

    result = _import_uc(_after_first_read(factory_a, rival)).commit(
        source, approved_overwrites=preview.overwrite_ids
    )

    assert outcome == ["blocked"]
    assert result.rolled_back is False and result.inserted == 2
    assert _ledger(factory_a) == {
        "2026_01_005": ("row1", 555),
        "2026_01_001": ("imported", 222),
    }


def _seed_two(factory):
    _import_uc(factory).commit(SpreadsheetSource(
        "seed.csv", _HEAD + b"one,100,2026_01_001\ntwo,200,2026_01_002\n",
    ))


def test_an_approved_security_that_is_gone_at_commit_fails_the_whole_import(two_writers):
    factory_a, factory_b = two_writers
    _seed_two(factory_a)
    source = SpreadsheetSource(
        "in.csv", _HEAD + b"fresh,5,2026_01_005\nrewritten,999,2026_01_001\n"
    )
    preview = _import_uc(factory_a).preview(source)
    assert set(preview.overwrite_ids) == {"2026_01_001"}
    DeleteSecurity(factory_b).execute("2026_01_001")

    result = _import_uc(factory_a).commit(source, approved_overwrites=preview.overwrite_ids)

    assert _ledger(factory_a) == {"2026_01_002": ("two", 200)}
    assert result.rolled_back is True
    assert result.error_items[0].code is ImportMessageCode.LEDGER_CHANGED


def test_an_approved_id_that_now_names_another_security_fails_the_whole_import(two_writers):
    """The owner approved replacing 2026_01_002 (database id 2). Before the
    commit that security and 001 were deleted and 002 was created again: same
    reference id, different database id. It is not the security the owner saw."""
    factory_a, factory_b = two_writers
    _seed_two(factory_a)
    source = SpreadsheetSource("in.csv", _HEAD + b"rewritten,999,2026_01_002\n")
    preview = _import_uc(factory_a).preview(source)
    approved_id = preview.overwrite_ids["2026_01_002"]
    DeleteSecurity(factory_b).execute("2026_01_002")
    DeleteSecurity(factory_b).execute("2026_01_001")
    _import_uc(factory_b).commit(SpreadsheetSource("again.csv", _HEAD + b"newer,333,2026_01_002\n"))
    with factory_b() as uow:
        assert uow.securities.get_by_reference_id("2026_01_002").id != approved_id

    result = _import_uc(factory_a).commit(source, approved_overwrites=preview.overwrite_ids)

    assert _ledger(factory_a) == {"2026_01_002": ("newer", 333)}
    assert result.rolled_back is True
    assert result.error_items[0].code is ImportMessageCode.LEDGER_CHANGED


def test_a_commit_with_nothing_approved_refuses_to_overwrite_an_existing_security(two_writers):
    factory_a, _ = two_writers
    _seed_two(factory_a)

    result = _import_uc(factory_a).commit(
        SpreadsheetSource("in.csv", _HEAD + b"rewritten,999,2026_01_001\n")
    )

    assert _ledger(factory_a) == {"2026_01_001": ("one", 100), "2026_01_002": ("two", 200)}
    assert result.rolled_back is True


# --- an update lands only on the security that was read (#83 review B2) ---------------


def test_an_update_never_lands_on_a_security_that_reused_the_database_id(two_writers):
    factory_a, factory_b = two_writers
    x = _create(factory_b).execute(_dto("x-borrower", 100))

    def rival():
        DeleteSecurity(factory_b).execute(x.reference_id)
        z = _create(factory_b).execute(_dto("z-borrower", 777))
        assert z.id == x.id  # SQLite reused the id, which is what this test is about

    with pytest.raises(SecurityNotFoundError):
        UpdateSecurity(_after_first_read(factory_a, rival), FixedClock(TODAY)).execute(
            x.reference_id, SecurityUpdateDTO(depositor_name="edited")
        )

    assert _ledger(factory_a) == {"2026_01_002": ("z-borrower", 777)}


def _short_busy_timeout(factory, milliseconds: int) -> None:
    """Make this factory's connections give up on a held write lock after `milliseconds`, so a
    test of the time-out does not wait the app's 5 s."""
    from sqlalchemy import event

    engine = factory().session.get_bind()
    event.listen(
        engine, "checkout",
        lambda dbapi, _record, _proxy: dbapi.execute(f"PRAGMA busy_timeout = {milliseconds}"),
    )


def test_a_desktop_import_that_cannot_get_the_lock_says_so_in_plain_words(two_writers):
    """Q61: another writer holds the ledger past the time-out. The import writes nothing and
    says so in one sentence, with none of the database's own text in it."""
    factory_a, factory_b = two_writers
    _short_busy_timeout(factory_a, 200)
    holder = factory_b()
    holder.lock_for_write()
    try:
        result = _import_uc(factory_a).commit(
            SpreadsheetSource("in.csv", _HEAD + b"one,100,2026_01_001\n")
        )
    finally:
        holder.rollback()

    assert result.rolled_back is True and (result.inserted, result.updated) == (0, 0)
    assert result.errors == [
        "The ledger is busy with another change. Nothing was imported. Try again in a moment."
    ]
    assert result.error_items[0].code is ImportMessageCode.LEDGER_BUSY
    assert _ledger(factory_a) == {}


def test_a_write_that_cannot_get_the_lock_raises_ledger_busy_not_a_database_error(two_writers):
    factory_a, factory_b = two_writers
    _short_busy_timeout(factory_a, 200)
    holder = factory_b()
    holder.lock_for_write()
    try:
        with pytest.raises(LedgerBusyError) as busy:
            _create(factory_a).execute(_dto("blocked", 1))
    finally:
        holder.rollback()

    assert "locked" not in str(busy.value) and busy.value.__cause__ is None
    _create(factory_a).execute(_dto("after", 2))  # the lock is free again
