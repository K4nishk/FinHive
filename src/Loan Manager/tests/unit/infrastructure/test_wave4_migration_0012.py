"""Wave 4 stack step: Alembic 0012 (the rate pair a report row was made with; Q131, Q70, Q113).

Built on the seeded demo ledger of `test_wave3_migrations.py`, taken to revision 0011 (the
revision before this one). Every step checks that no old row and no decrypted value moved, and
that no old ciphertext byte was rewritten: the columns are added in place and no table is rebuilt.
Every row that exists at the upgrade gets original = current (the owner's rule for Q131): no
earlier split was ever stored, so the current one is the best record of it.
"""

from __future__ import annotations

from decimal import Decimal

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
from sqlalchemy import inspect, select, text

from tests.sqlite_support import committed_connection

from . import test_wave3_migrations as wave3
from .test_wave3_migrations import R0011, SimpleLedger, _check_untouched, _same_shape

ledger_at_0004 = wave3.ledger  # the seeded ledger fixture, under its own name here

R0012 = "0012_report_record_original_rates"
NEW = ("original_interest_rate", "original_commission_rate")


@pytest.fixture
def ledger(ledger_at_0004):
    """The seeded ledger at revision 0011, the one before 0012."""
    upgrade_to(ledger_at_0004.engine, R0011)
    return ledger_at_0004


def _revision(ledger: SimpleLedger) -> str | None:
    with ledger.engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _pairs(ledger: SimpleLedger) -> list[tuple]:
    """(interest, commission, original interest, original commission) of every row, by id."""
    with ledger.factory() as session:
        return [
            tuple(row)
            for row in session.execute(
                select(
                    ReportRecordModel.interest_rate,
                    ReportRecordModel.commission_rate,
                    ReportRecordModel.original_interest_rate,
                    ReportRecordModel.original_commission_rate,
                ).order_by(ReportRecordModel.id)
            )
        ]


def _backups() -> list:
    folder = backup_service.BACKUP_DIR
    return sorted(folder.glob("*.db")) if folder.exists() else []


def test_the_ledger_under_test_is_at_0011_and_has_none_of_the_new_columns(ledger):
    assert _revision(ledger) == R0011
    assert not set(NEW) & set(ledger.columns("report_records"))


def test_0012_adds_two_nullable_rate_columns_and_touches_no_stored_byte(ledger, tmp_path):
    before = ledger.snapshot()

    upgrade_to(ledger.engine, R0012)

    assert _revision(ledger) == R0012
    for name in NEW:
        assert name in ledger.columns("report_records"), f"report_records.{name} was not added"
        assert ledger.columns("report_records")[name][3] == 0, f"{name} must be nullable"
    _same_shape(ledger, tmp_path, "report_records", NEW)  # the migration and the model agree
    _check_untouched(ledger, before)


def test_0012_gives_every_existing_row_its_current_rate_pair_as_the_original(ledger):
    # a split that is not the seeded 12 + 6, so a copy of the wrong column would show
    with committed_connection(ledger.path) as raw:
        raw.execute("UPDATE report_records SET interest_rate = 13.5, commission_rate = 4.5")

    upgrade_to(ledger.engine, R0012)

    assert _pairs(ledger) == [
        (Decimal("13.50"), Decimal("4.50"), Decimal("13.50"), Decimal("4.50"))
    ]


def test_0012_columns_are_plaintext_rates_like_the_current_ones_so_nothing_new_is_encrypted(
    ledger,
):
    upgrade_to(ledger.engine, R0012)

    columns = ledger.columns("report_records")
    assert not any(name.endswith("_ct") for name in NEW)
    for name in NEW:
        assert columns[name][2].upper() == columns["interest_rate"][2].upper() == "NUMERIC(5, 2)"
    assert {c.name for c in ReportRecordModel.__table__.columns} >= set(NEW)


def test_0012_downgrade_removes_only_the_columns(ledger):
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0012)

    downgrade_to(ledger.engine, R0011)

    assert _revision(ledger) == R0011
    assert not set(NEW) & set(ledger.columns("report_records"))
    _check_untouched(ledger, before)


def test_0012_is_a_no_op_on_a_ledger_that_create_all_already_gave_the_columns(tmp_path):
    path = tmp_path / "new.db"
    engine = create_sqlite_engine(path)
    Base.metadata.create_all(engine)  # the current models: both columns are already there

    upgrade_to(engine, R0012)

    with committed_connection(path) as raw:
        names = [r[1] for r in raw.execute("PRAGMA table_info(report_records)")]
    assert [names.count(n) for n in NEW] == [1, 1]
    engine.dispose()


def test_0012_skips_a_ledger_that_has_no_tables_yet(tmp_path):
    engine = create_sqlite_engine(tmp_path / "empty.db")

    upgrade_to(engine, R0012)
    downgrade_to(engine, R0011)

    assert "report_records" not in inspect(engine).get_table_names()
    engine.dispose()


def test_upgrading_twice_with_the_stamp_forgotten_keeps_an_original_already_set(ledger):
    upgrade_to(ledger.engine, R0012)
    with committed_connection(ledger.path) as raw:  # a row changed in Modify after the upgrade
        raw.execute("UPDATE report_records SET interest_rate = 13.5, commission_rate = 4.5")
        raw.execute("DROP TABLE alembic_version")  # forget the stamp: every step must check first
    shape = list(ledger.columns("report_records"))

    upgrade_to_head(ledger.engine)

    assert list(ledger.columns("report_records")) == shape
    assert _pairs(ledger) == [
        (Decimal("13.50"), Decimal("4.50"), Decimal("12.00"), Decimal("6.00"))
    ]


def test_round_trip_up_down_up_leaves_every_old_row_and_decrypted_value_unchanged(ledger):
    """The seeded demo ledger, 0011 -> 0012 -> 0011 -> 0012. The fingerprint is the raw stored
    bytes and the decrypted value of every pre-0012 column (what `snapshot()` reads), compared at
    each step. The originals are filled again from the current pair by the second upgrade."""
    before = ledger.snapshot()
    assert len(before["raw"]["report_records"]) == 1

    upgrade_to(ledger.engine, R0012)
    _check_untouched(ledger, before)
    assert _pairs(ledger)[0][2:] == (Decimal("12.00"), Decimal("6.00"))

    downgrade_to(ledger.engine, R0011)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0011
    assert not set(NEW) & set(ledger.columns("report_records"))

    upgrade_to(ledger.engine, R0012)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0012
    assert _pairs(ledger)[0][2:] == (Decimal("12.00"), Decimal("6.00"))


def test_there_is_exactly_one_alembic_head_and_0012_sits_under_the_hosting_pair():
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    script = ScriptDirectory.from_config(cfg)

    assert script.get_heads() == ["0015_hosted_key_state"]  # 0013, 0014: hosting lane HFIX2; 0015: lane KEYDUE
    assert script.get_revision(R0012).down_revision == R0011  # the chain stays linear


@pytest.fixture
def container(ledger, monkeypatch):
    monkeypatch.setattr(DatabaseSession, "_engine", ledger.engine)
    return Container()


def test_first_start_makes_one_backup_before_0011_to_0012_and_the_second_makes_none(
    ledger, container
):
    assert _backups() == []

    container.upgrade_ledger()  # first start on a ledger at 0011

    made = _backups()
    assert len(made) == 1, f"expected one backup before 0011 -> head, found {len(made)}"
    copy = made[0]
    assert copy.name.startswith("pre-migration-0011-to-0015-")
    engine = create_sqlite_engine(copy)
    try:
        with engine.connect() as connection:
            names = {c["name"] for c in inspect(connection).get_columns("report_records")}
        assert not set(NEW) & names  # the copy is the OLD schema
    finally:
        engine.dispose()
    assert _revision(ledger) == "0015_hosted_key_state"

    container.upgrade_ledger()  # second start: already at head

    assert _backups() == [copy]
