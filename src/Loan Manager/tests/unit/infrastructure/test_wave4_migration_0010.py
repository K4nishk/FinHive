"""Wave 4, lane W-M: Alembic 0010 (what a report row said before its first change).

Built on the seeded demo ledger of `test_wave3_migrations.py`, taken to revision 0009 (the
revision before this one). Every step checks that no row and no decrypted value moved, and that no
old ciphertext byte was rewritten: the columns are added in place and no table is rebuilt.
"""

from __future__ import annotations

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from loan_manager.container import Container
from loan_manager.infrastructure.alembic_migrations import (
    SCRIPT_LOCATION,
    downgrade_to,
    upgrade_to,
    upgrade_to_head,
)
from loan_manager.infrastructure.database.models import Base, ReportRecordModel
from loan_manager.infrastructure.database.session import DatabaseSession, create_sqlite_engine
from loan_manager.infrastructure.recovery import backup_service
from sqlalchemy import inspect, text

from tests.sqlite_support import committed_connection

from . import test_wave3_migrations as wave3
from .test_wave3_migrations import (
    HEAD,
    R0008,
    R0009,
    R0010,
    R0011,
    SimpleLedger,
    _check_untouched,
    _same_shape,
)

ledger_at_0004 = wave3.ledger  # the seeded ledger fixture, under its own name here

NEW = ("original_period", "original_unit", "original_tds")


@pytest.fixture
def ledger(ledger_at_0004):
    """The seeded ledger at revision 0009, the one before 0010."""
    upgrade_to(ledger_at_0004.engine, R0009)
    return ledger_at_0004


def _revision(ledger: SimpleLedger) -> str | None:
    with ledger.engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _backups() -> list:
    folder = backup_service.BACKUP_DIR
    return sorted(folder.glob("*.db")) if folder.exists() else []


def test_the_ledger_under_test_is_at_0009_and_has_none_of_the_new_columns(ledger):
    assert _revision(ledger) == R0009
    for name in NEW:
        assert name not in ledger.columns("report_records")


def test_0010_adds_three_nullable_columns_and_touches_no_stored_byte(ledger, tmp_path):
    before = ledger.snapshot()

    upgrade_to(ledger.engine, R0010)

    assert _revision(ledger) == R0010
    for name in NEW:
        assert name in ledger.columns("report_records"), f"report_records.{name} was not added"
        assert ledger.columns("report_records")[name][3] == 0, f"{name} must be nullable"
    _same_shape(ledger, tmp_path, "report_records", NEW)  # the migration and the model agree
    with committed_connection(ledger.path) as raw:  # every existing row: NULL, "never changed"
        found = raw.execute(
            "SELECT original_period, original_unit, original_tds FROM report_records"
        )
        assert found.fetchall() == [(None, None, None)]
    _check_untouched(ledger, before)


def test_0010_columns_are_plaintext_terms_not_amounts_so_nothing_new_is_encrypted(ledger):
    upgrade_to(ledger.engine, R0010)

    assert not any(name.endswith("_ct") for name in NEW)
    assert ledger.columns("report_records")["original_period"][2].upper() == "INTEGER"
    assert ledger.columns("report_records")["original_unit"][2].upper().startswith("VARCHAR")
    assert {c.name for c in ReportRecordModel.__table__.columns} >= set(NEW)


def test_0010_downgrade_removes_only_the_columns(ledger):
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0010)

    downgrade_to(ledger.engine, R0009)

    assert _revision(ledger) == R0009
    for name in NEW:
        assert name not in ledger.columns("report_records")
    _check_untouched(ledger, before)


def test_0010_downgrade_forgets_what_was_written_in_the_new_columns_only(ledger):
    upgrade_to(ledger.engine, R0010)
    with committed_connection(ledger.path) as raw:
        raw.execute(
            "UPDATE report_records SET original_period = 3, original_unit = 'months', "
            "original_tds = 0"
        )
    before = ledger.snapshot()

    downgrade_to(ledger.engine, R0009)

    _check_untouched(ledger, before)


def test_0010_is_a_no_op_on_a_ledger_that_create_all_already_gave_the_columns(tmp_path):
    path = tmp_path / "new.db"
    engine = create_sqlite_engine(path)
    Base.metadata.create_all(engine)  # the current models: every 0010 column is already there

    upgrade_to(engine, R0010)

    with committed_connection(path) as raw:
        names = [r[1] for r in raw.execute("PRAGMA table_info(report_records)")]
    assert [names.count(n) for n in NEW] == [1, 1, 1]
    engine.dispose()


def test_0010_skips_a_ledger_that_has_no_tables_yet(tmp_path):
    engine = create_sqlite_engine(tmp_path / "empty.db")

    upgrade_to(engine, R0010)
    downgrade_to(engine, R0009)

    assert "report_records" not in inspect(engine).get_table_names()
    engine.dispose()


def test_upgrading_to_0010_twice_with_the_stamp_forgotten_changes_nothing(ledger):
    upgrade_to(ledger.engine, R0010)
    before = ledger.snapshot()
    shape = list(ledger.columns("report_records"))
    with committed_connection(ledger.path) as raw:  # forget the stamp: every step must check first
        raw.execute("DROP TABLE alembic_version")

    upgrade_to_head(ledger.engine)

    later = {"original_interest_rate", "original_commission_rate"}  # 0012 adds these on the way
    assert [c for c in ledger.columns("report_records") if c not in later] == shape
    _check_untouched(ledger, before)


def test_round_trip_up_down_up_leaves_every_row_and_decrypted_value_unchanged(ledger):
    """The proof the brief asks for: the seeded demo ledger, 0009 -> 0010 -> 0009 -> 0010. The
    fingerprint is the raw stored bytes and the decrypted value of every pre-0010 column (what
    `snapshot()` reads), compared at each step."""
    before = ledger.snapshot()
    assert len(before["raw"]["loans"]) > 0 and len(before["raw"]["report_records"]) == 1

    upgrade_to(ledger.engine, R0010)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0010

    downgrade_to(ledger.engine, R0009)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0009
    assert not set(NEW) & set(ledger.columns("report_records"))

    upgrade_to(ledger.engine, R0010)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0010 and set(NEW) <= set(ledger.columns("report_records"))


def test_there_is_exactly_one_alembic_head_and_0010_sits_under_0011():
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    script = ScriptDirectory.from_config(cfg)

    assert script.get_heads() == [HEAD]  # 0011 is lane DEL's, 0012 the stack's, on top
    assert script.get_revision(R0011).down_revision == R0010  # the chain stays linear
    assert script.get_revision(R0010).down_revision == R0009


@pytest.fixture
def container(ledger, monkeypatch):
    monkeypatch.setattr(DatabaseSession, "_engine", ledger.engine)
    return Container()


def test_first_start_makes_one_backup_before_0009_to_0010_and_the_second_makes_none(
    ledger, container
):
    assert _backups() == []

    container.upgrade_ledger()  # first start on a ledger at 0009

    made = _backups()
    assert len(made) == 1, f"expected one backup before 0009 -> 0012, found {len(made)}"
    copy = made[0]
    assert copy.name.startswith("pre-migration-0009-to-0015-")  # to the head, 0015 (hosted key date)
    engine = create_sqlite_engine(copy)
    try:
        with engine.connect() as connection:
            names = {c["name"] for c in inspect(connection).get_columns("report_records")}
        assert not set(NEW) & names  # the copy is the OLD schema
    finally:
        engine.dispose()
    assert _revision(ledger) == HEAD

    container.upgrade_ledger()  # second start: already at head

    assert _backups() == [copy]


def test_0008_still_upgrades_through_0009_and_0010_to_the_head_in_one_start(ledger_at_0004):
    upgrade_to(ledger_at_0004.engine, R0008)

    upgrade_to_head(ledger_at_0004.engine)

    assert _revision(ledger_at_0004) == HEAD
    assert set(NEW) <= set(ledger_at_0004.columns("report_records"))
    assert "asked_by" in ledger_at_0004.columns("agent_turns")
