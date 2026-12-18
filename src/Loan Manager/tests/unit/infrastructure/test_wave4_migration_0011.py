"""Wave 4, lane DEL: Alembic 0011 (when a report was decided, and when it deletes itself).

Built on the seeded demo ledger of `test_wave3_migrations.py`, taken to revision 0010 (the
revision before this one). Every step checks that no old row and no decrypted value moved, and
that no old ciphertext byte was rewritten: the columns are added in place and no table is rebuilt.
The upgrade counts each existing report's expiry from the upgrade time (Q122), by its status.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from dateutil.relativedelta import relativedelta
from loan_manager.container import Container
from loan_manager.infrastructure.alembic_migrations import (
    SCRIPT_LOCATION,
    downgrade_to,
    upgrade_to,
    upgrade_to_head,
)
from loan_manager.infrastructure.database.models import Base, ReportModel
from loan_manager.infrastructure.database.session import DatabaseSession, create_sqlite_engine
from loan_manager.infrastructure.recovery import backup_service
from sqlalchemy import inspect, select, text

from tests.sqlite_support import committed_connection

from . import test_wave3_migrations as wave3
from .test_wave3_migrations import (
    HEAD,
    R0010,
    R0011,
    R0012,
    SimpleLedger,
    _check_untouched,
    _same_shape,
)

ledger_at_0004 = wave3.ledger  # the seeded ledger fixture, under its own name here

NEW = ("decided_at", "expires_at")
INDEX = "ix_reports_expires_at"
RID = "RPT_20260301_001"  # the seeded ledger's one report (pending)


@pytest.fixture
def ledger(ledger_at_0004):
    """The seeded ledger at revision 0010, the one before 0011."""
    upgrade_to(ledger_at_0004.engine, R0010)
    return ledger_at_0004


def _revision(ledger: SimpleLedger) -> str | None:
    with ledger.engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _indexes(ledger: SimpleLedger) -> set[str]:
    with committed_connection(ledger.path) as raw:
        return {r[1] for r in raw.execute("PRAGMA index_list(reports)")}


def _lifecycle(ledger: SimpleLedger) -> tuple[datetime | None, datetime | None]:
    with ledger.factory() as session:
        return session.execute(
            select(ReportModel.decided_at, ReportModel.expires_at).where(
                ReportModel.report_id == RID
            )
        ).one()


def _set_status(ledger: SimpleLedger, stored: str) -> None:
    with committed_connection(ledger.path) as raw:
        raw.execute("UPDATE reports SET status = ? WHERE report_id = ?", (stored, RID))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


IST = timezone(timedelta(hours=5, minutes=30))


def _plus_in_ist(naive_utc: datetime, life) -> datetime:
    """`life` added on India's calendar, back as naive UTC (how the column keeps it)."""
    moment = naive_utc.replace(tzinfo=timezone.utc).astimezone(IST) + life
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _migration_module():
    """0011's own module, loaded from its file (Alembic loads it the same way)."""
    import importlib.util

    path = SCRIPT_LOCATION / "versions" / "0011_report_decided_and_expires.py"
    spec = importlib.util.spec_from_file_location("lane_del_0011", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _backups() -> list:
    folder = backup_service.BACKUP_DIR
    return sorted(folder.glob("*.db")) if folder.exists() else []


def test_the_ledger_under_test_is_at_0010_and_has_none_of_the_new_columns(ledger):
    assert _revision(ledger) == R0010
    assert not set(NEW) & set(ledger.columns("reports"))
    assert INDEX not in _indexes(ledger)


def test_0011_adds_two_nullable_columns_and_the_index_and_touches_no_stored_byte(
    ledger, tmp_path
):
    before = ledger.snapshot()

    upgrade_to(ledger.engine, R0011)

    assert _revision(ledger) == R0011
    for name in NEW:
        assert name in ledger.columns("reports"), f"reports.{name} was not added"
        assert ledger.columns("reports")[name][3] == 0, f"{name} must be nullable"
    _same_shape(ledger, tmp_path, "reports", NEW)  # the migration and the model agree
    assert INDEX in _indexes(ledger)
    with committed_connection(ledger.path) as raw:  # the index the model names, on expires_at
        assert [r[2] for r in raw.execute(f"PRAGMA index_info({INDEX})")] == ["expires_at"]
    _check_untouched(ledger, before)


@pytest.mark.parametrize(
    ("stored", "life"),
    [
        ("Pending", relativedelta(months=3)),
        ("Declined", timedelta(days=7)),
        ("Approved", relativedelta(months=6)),
        ("Reverted", relativedelta(months=6)),
    ],
)
def test_0011_counts_each_existing_reports_expiry_from_the_upgrade_by_its_status(
    ledger, stored, life
):
    _set_status(ledger, stored)
    start = _utc_now()

    upgrade_to(ledger.engine, R0011)

    end = _utc_now()
    decided_at, expires_at = _lifecycle(ledger)
    assert decided_at is None  # no decision time is known for a report made before 0011
    assert expires_at is not None
    assert _plus_in_ist(start, life) <= expires_at <= _plus_in_ist(end, life)


@pytest.mark.parametrize(
    ("upgraded_utc", "stored", "expected_utc"),
    [
        # 02:00 IST on 1 Mar 2027 is still 28 Feb in UTC: India's calendar gives 1 Sep, not 28 Aug
        (datetime(2027, 2, 28, 20, 30), "Approved", datetime(2027, 8, 31, 20, 30)),
        # 28 Feb 20:00 UTC is 1 Mar 01:30 IST: + 3 months is 1 Jun IST (31 May UTC), not 28 May
        (datetime(2027, 2, 28, 20, 0), "Pending", datetime(2027, 5, 31, 20, 0)),
        # 7 days are 7 x 24 hours on either calendar
        (datetime(2026, 12, 31, 19, 0), "Declined", datetime(2027, 1, 7, 19, 0)),
    ],
)
def test_0011_counts_its_months_on_indias_calendar_not_utcs(upgraded_utc, stored, expected_utc):
    module = _migration_module()
    when = upgraded_utc.replace(tzinfo=timezone.utc)

    assert module.expiry_from(when, module.LIFE[stored]) == expected_utc


TALLY = "agent_decision_tally"


def _tally_columns(path) -> list[tuple]:
    """(name, type, notnull, pk) of each tally column."""
    with committed_connection(path) as raw:
        info = raw.execute("PRAGMA table_info(agent_decision_tally)").fetchall()
    return [(r[1], r[2].upper(), r[3], r[5]) for r in info]


def _tables(ledger: SimpleLedger) -> set[str]:
    return set(inspect(ledger.engine).get_table_names())


def test_0011_adds_the_empty_agent_decision_tally_and_the_downgrade_drops_it(ledger):
    """N2: the counts of decided agent reports deleted later. Counts only, so nothing encrypted;
    it starts empty (nothing was deleted before 0011), and create_all makes the same table."""
    assert TALLY not in _tables(ledger)

    upgrade_to(ledger.engine, R0011)

    columns = _tally_columns(ledger.path)
    with committed_connection(ledger.path) as raw:
        assert raw.execute("SELECT COUNT(*) FROM agent_decision_tally").fetchone() == (0,)
    assert columns == [("outcome", "VARCHAR(16)", 1, 1), ("reports", "INTEGER", 1, 0)]
    fresh = create_sqlite_engine(ledger.path.parent / "fresh.db")
    Base.metadata.create_all(fresh)
    fresh.dispose()
    assert _tally_columns(ledger.path.parent / "fresh.db") == columns

    downgrade_to(ledger.engine, R0010)

    assert TALLY not in _tables(ledger)


def test_0011_columns_are_plaintext_times_so_nothing_new_is_encrypted(ledger):
    upgrade_to(ledger.engine, R0011)

    assert not any(name.endswith("_ct") for name in NEW)
    for name in NEW:
        assert ledger.columns("reports")[name][2].upper() == "DATETIME"
    assert {c.name for c in ReportModel.__table__.columns} >= set(NEW)


def test_0011_downgrade_removes_only_the_columns_and_the_index(ledger):
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0011)

    downgrade_to(ledger.engine, R0010)

    assert _revision(ledger) == R0010
    assert not set(NEW) & set(ledger.columns("reports"))
    assert INDEX not in _indexes(ledger)
    _check_untouched(ledger, before)


def test_0011_is_a_no_op_on_a_ledger_that_create_all_already_gave_the_columns(tmp_path):
    path = tmp_path / "new.db"
    engine = create_sqlite_engine(path)
    Base.metadata.create_all(engine)  # the current models: both columns and the index are there

    upgrade_to(engine, R0011)

    with committed_connection(path) as raw:
        names = [r[1] for r in raw.execute("PRAGMA table_info(reports)")]
        indexes = [r[1] for r in raw.execute("PRAGMA index_list(reports)")]
    assert [names.count(n) for n in NEW] == [1, 1]
    assert indexes.count(INDEX) == 1
    engine.dispose()


def test_0011_skips_a_ledger_that_has_no_tables_yet(tmp_path):
    engine = create_sqlite_engine(tmp_path / "empty.db")

    upgrade_to(engine, R0011)
    downgrade_to(engine, R0010)

    assert "reports" not in inspect(engine).get_table_names()
    engine.dispose()


def test_upgrading_twice_with_the_stamp_forgotten_keeps_an_expiry_already_set(ledger):
    upgrade_to(ledger.engine, R0011)
    kept = datetime(2030, 1, 1, 12, 0)
    with ledger.factory() as session:  # a report whose clock is already running
        session.query(ReportModel).filter(ReportModel.report_id == RID).update(
            {"expires_at": kept}, synchronize_session=False
        )
        session.commit()
    shape = list(ledger.columns("reports"))
    with committed_connection(ledger.path) as raw:  # forget the stamp: every step must check first
        raw.execute("DROP TABLE alembic_version")

    upgrade_to_head(ledger.engine)

    assert list(ledger.columns("reports")) == shape
    assert _lifecycle(ledger) == (None, kept)


def test_round_trip_up_down_up_leaves_every_old_row_and_decrypted_value_unchanged(ledger):
    """The proof the brief asks for: the seeded demo ledger, 0010 -> 0011 -> 0010 -> 0011. The
    fingerprint is the raw stored bytes and the decrypted value of every pre-0011 column (what
    `snapshot()` reads), compared at each step. The new `expires_at` is counted again from the
    second upgrade, as the first one's is gone with the downgrade."""
    before = ledger.snapshot()
    assert len(before["raw"]["loans"]) > 0 and len(before["raw"]["reports"]) == 1

    upgrade_to(ledger.engine, R0011)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0011 and _lifecycle(ledger)[1] is not None

    downgrade_to(ledger.engine, R0010)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0010
    assert not set(NEW) & set(ledger.columns("reports"))

    upgrade_to(ledger.engine, R0011)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0011 and set(NEW) <= set(ledger.columns("reports"))
    assert _lifecycle(ledger)[1] is not None


def test_there_is_exactly_one_alembic_head_and_0011_sits_under_0012():
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    script = ScriptDirectory.from_config(cfg)

    assert script.get_heads() == [HEAD]  # 0012 is the stack's (Q131), on top
    assert script.get_revision(R0012).down_revision == R0011
    assert script.get_revision(R0011).down_revision == R0010  # the chain stays linear


@pytest.fixture
def container(ledger, monkeypatch):
    monkeypatch.setattr(DatabaseSession, "_engine", ledger.engine)
    return Container()


def test_first_start_makes_one_backup_before_0010_to_0011_and_the_second_makes_none(
    ledger, container
):
    assert _backups() == []

    container.upgrade_ledger()  # first start on a ledger at 0010

    made = _backups()
    assert len(made) == 1, f"expected one backup before 0010 -> 0012, found {len(made)}"
    copy = made[0]
    assert copy.name.startswith("pre-migration-0010-to-0015-")  # to the head, 0015 (hosted key date)
    engine = create_sqlite_engine(copy)
    try:
        with engine.connect() as connection:
            names = {c["name"] for c in inspect(connection).get_columns("reports")}
        assert not set(NEW) & names  # the copy is the OLD schema
    finally:
        engine.dispose()
    assert _revision(ledger) == HEAD

    container.upgrade_ledger()  # second start: already at head

    assert _backups() == [copy]
