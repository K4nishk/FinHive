"""Wave 4, lane W4-0: Alembic 0009 (who asked, who modified, who decided).

Built on the seeded demo ledger of `test_wave3_migrations.py`, taken to revision 0008 (the revision
before this one). Every step checks that no row and no decrypted value moved, and that no old
ciphertext byte was rewritten: the columns are added in place and no table is rebuilt.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.application.interfaces.turn_recorder import TurnRecord
from loan_manager.container import Container
from loan_manager.infrastructure.alembic_migrations import (
    SCRIPT_LOCATION,
    downgrade_to,
    upgrade_to,
    upgrade_to_head,
)
from loan_manager.infrastructure.database.models import AgentTurnModel, Base, ReportModel
from loan_manager.infrastructure.database.session import DatabaseSession, create_sqlite_engine
from loan_manager.infrastructure.recovery import backup_service
from loan_manager.infrastructure.repositories.sqlalchemy_turn_recorder import (
    SqlAlchemyTurnRecorder,
)
from sqlalchemy import inspect, text

from tests.sqlite_support import committed_connection

from . import test_wave3_migrations as wave3
from .test_wave3_migrations import (
    HEAD,
    R0008,
    R0009,
    R0012,
    SimpleLedger,
    _check_untouched,
    _same_shape,
)

ledger_at_0004 = wave3.ledger  # the seeded ledger fixture, under its own name here

INDEX = "ix_agent_turns_asked_by_created_at"
REPORT_COLUMNS = ("modified_by", "modified_at", "decided_by")


@pytest.fixture
def ledger(ledger_at_0004):
    """The seeded ledger at revision 0008, the one before 0009."""
    upgrade_to(ledger_at_0004.engine, R0008)
    return ledger_at_0004


def _revision(ledger: SimpleLedger) -> str | None:
    with ledger.engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _index_columns(ledger: SimpleLedger) -> dict[str, list[str]]:
    return {
        i["name"]: list(i["column_names"])
        for i in inspect(ledger.engine).get_indexes("agent_turns")
    }


def _backups() -> list:
    folder = backup_service.BACKUP_DIR
    return sorted(folder.glob("*.db")) if folder.exists() else []


# --- the fixture itself ------------------------------------------------------------------


def test_the_ledger_under_test_is_at_0008_and_has_none_of_the_new_columns(ledger):
    assert _revision(ledger) == R0008
    assert "asked_by" not in ledger.columns("agent_turns")
    for name in REPORT_COLUMNS:
        assert name not in ledger.columns("reports")
    assert INDEX not in _index_columns(ledger)


# --- upgrade ----------------------------------------------------------------------------


def test_0009_adds_nullable_columns_and_touches_no_stored_byte(ledger, tmp_path):
    before = ledger.snapshot()

    upgrade_to(ledger.engine, R0009)

    assert _revision(ledger) == R0009
    for table, names in (("agent_turns", ["asked_by"]), ("reports", list(REPORT_COLUMNS))):
        for name in names:
            assert name in ledger.columns(table), f"{table}.{name} was not added"
            assert ledger.columns(table)[name][3] == 0, f"{table}.{name} must be nullable"
        _same_shape(ledger, tmp_path, table, names)
    with committed_connection(ledger.path) as raw:  # every existing row: NULL (accepted)
        assert raw.execute("SELECT asked_by FROM agent_turns").fetchall() == [(None,)]
        found = raw.execute("SELECT modified_by, modified_at, decided_by FROM reports")
        assert found.fetchall() == [(None, None, None)]
    _check_untouched(ledger, before)


def test_0009_indexes_the_asker_with_the_turn_time(ledger):
    upgrade_to(ledger.engine, R0009)

    assert _index_columns(ledger).get(INDEX) == ["asked_by", "created_at"]


def test_0009_makes_no_second_column_for_item_21_because_owner_edited_records_it(ledger):
    """D-19 item 21 (did the owner change a line before approval) is `reports.owner_edited`
    since Alembic 0003, so 0009 adds no `edited_before_approval`."""
    upgrade_to(ledger.engine, R0009)

    assert "owner_edited" in ledger.columns("reports")
    assert "edited_before_approval" not in ledger.columns("reports")
    assert "edited_before_approval" not in {c.name for c in ReportModel.__table__.columns}


def test_0009_columns_are_user_ids_not_names_so_nothing_new_is_encrypted(ledger):
    upgrade_to(ledger.engine, R0009)

    for column in (*REPORT_COLUMNS, "asked_by"):
        assert not column.endswith("_ct")
    assert ledger.columns("agent_turns")["asked_by"][2].upper().startswith("VARCHAR")


# --- downgrade --------------------------------------------------------------------------


def test_0009_downgrade_removes_only_the_columns_and_the_index(ledger):
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0009)

    downgrade_to(ledger.engine, R0008)

    assert _revision(ledger) == R0008
    assert "asked_by" not in ledger.columns("agent_turns")
    for name in REPORT_COLUMNS:
        assert name not in ledger.columns("reports")
    assert INDEX not in _index_columns(ledger)
    _check_untouched(ledger, before)


def test_0009_downgrade_forgets_what_was_written_in_the_new_columns_only(ledger):
    upgrade_to_head(ledger.engine)
    with ledger.factory() as session:
        session.get(AgentTurnModel, "turn-0001").asked_by = "u-1"
        session.query(ReportModel).update({"decided_by": "u-2"})
        session.commit()
    before = ledger.snapshot()

    downgrade_to(ledger.engine, R0008)

    _check_untouched(ledger, before)


# --- idempotent -------------------------------------------------------------------------


def test_0009_is_a_no_op_on_a_ledger_that_create_all_already_gave_the_columns(tmp_path):
    path = tmp_path / "new.db"
    engine = create_sqlite_engine(path)
    Base.metadata.create_all(engine)  # the current models: every 0009 column is already there

    upgrade_to(engine, R0009)

    with committed_connection(path) as raw:
        assert [r[1] for r in raw.execute("PRAGMA table_info(agent_turns)")].count("asked_by") == 1
        assert [r[1] for r in raw.execute("PRAGMA table_info(reports)")].count("decided_by") == 1
    assert [i["name"] for i in inspect(engine).get_indexes("agent_turns")].count(INDEX) == 1
    engine.dispose()


def test_0009_skips_a_ledger_that_has_no_tables_yet(tmp_path):
    engine = create_sqlite_engine(tmp_path / "empty.db")

    upgrade_to(engine, R0009)
    downgrade_to(engine, R0008)

    assert "agent_turns" not in inspect(engine).get_table_names()
    engine.dispose()


def test_upgrading_to_0009_twice_with_the_stamp_forgotten_changes_nothing(ledger):
    upgrade_to(ledger.engine, R0009)
    before = ledger.snapshot()
    later = {"decided_at", "expires_at"}  # 0011 (lane DEL) adds these on the way to the head

    def shape_now() -> dict:
        return {
            t: [c for c in ledger.columns(t) if c not in later] for t in ("agent_turns", "reports")
        }

    shape = shape_now()
    with committed_connection(ledger.path) as raw:  # forget the stamp: every step must check first
        raw.execute("DROP TABLE alembic_version")

    upgrade_to_head(ledger.engine)

    assert shape_now() == shape
    assert list(_index_columns(ledger)).count(INDEX) == 1
    _check_untouched(ledger, before)


# --- the round trip ---------------------------------------------------------------------


def test_round_trip_up_down_up_leaves_every_row_and_decrypted_value_unchanged(ledger):
    """The proof the brief asks for: a demo ledger with rows, 0008 -> 0009 -> 0008 -> 0009.
    The fingerprint is the raw stored bytes and the decrypted value of every pre-0009 column
    (what `snapshot()` reads), compared at each step."""
    before = ledger.snapshot()
    assert len(before["raw"]["loans"]) > 0 and len(before["raw"]["agent_turns"]) == 1

    upgrade_to(ledger.engine, R0009)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0009

    downgrade_to(ledger.engine, R0008)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0008 and "asked_by" not in ledger.columns("agent_turns")

    upgrade_to(ledger.engine, R0009)
    _check_untouched(ledger, before)
    assert _revision(ledger) == R0009 and INDEX in _index_columns(ledger)


def test_there_is_still_exactly_one_alembic_head():
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))

    # 0010 is W-M's, 0011 DEL's, 0012 the stack's (Q131)
    assert ScriptDirectory.from_config(cfg).get_heads() == [HEAD]


# --- the turn recorder ------------------------------------------------------------------


def _turn_record(asked_by: str | None) -> TurnRecord:
    return TurnRecord(
        conversation_id="conv-9",
        turn_id="turn-9",
        prompt_version="pv-9",
        user_text="which loans are overdue",
        outcome=TurnOutcome.ANSWERED,
        step_count=1,
        events=(),
        completions=(),
        latency_ms=5,
        asked_by=asked_by,
    )


def test_the_turn_recorder_writes_asked_by_to_the_column_and_keeps_the_copy_in_the_trace(ledger):
    upgrade_to_head(ledger.engine)
    recorder = SqlAlchemyTurnRecorder(
        ledger.factory, now=lambda: datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
    )

    recorder.record(_turn_record("user-42"))

    assert recorder.failure_count == 0
    with committed_connection(ledger.path) as raw:
        (stored,) = raw.execute("SELECT asked_by FROM agent_turns WHERE id='turn-9'").fetchone()
    assert stored == "user-42"
    with ledger.factory() as session:
        assert session.get(AgentTurnModel, "turn-9").react_trace["asked_by"] == "user-42"


def test_a_turn_with_no_known_asker_leaves_the_column_null(ledger):
    upgrade_to_head(ledger.engine)
    recorder = SqlAlchemyTurnRecorder(ledger.factory)

    recorder.record(_turn_record(None))

    with committed_connection(ledger.path) as raw:
        (stored,) = raw.execute("SELECT asked_by FROM agent_turns WHERE id='turn-9'").fetchone()
    assert stored is None


def test_a_per_user_list_of_turns_is_served_by_the_index(ledger):
    upgrade_to_head(ledger.engine)
    with committed_connection(ledger.path) as raw:
        plan = raw.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM agent_turns "
            "WHERE asked_by = 'u' ORDER BY created_at DESC"
        ).fetchall()

    assert any(INDEX in row[3] for row in plan), plan


# --- the backup before 0008 -> 0009 -----------------------------------------------------


@pytest.fixture
def container(ledger, monkeypatch):
    monkeypatch.setattr(DatabaseSession, "_engine", ledger.engine)
    return Container()


def test_first_start_makes_one_backup_before_the_upgrade_from_0008_and_the_second_makes_none(
    ledger, container
):
    assert _backups() == []

    container.upgrade_ledger()  # first start on a ledger at 0008

    made = _backups()
    assert len(made) == 1, f"expected one backup before 0008 -> 0009, found {len(made)}"
    copy = made[0]
    assert copy.name.startswith("pre-migration-0008-to-0013-")  # to the head, 0013 (hosting)
    engine = create_sqlite_engine(copy)
    try:
        with engine.connect() as connection:
            names = {c["name"] for c in inspect(connection).get_columns("agent_turns")}
        assert "asked_by" not in names  # the copy is the OLD schema
    finally:
        engine.dispose()
    assert _revision(ledger) == HEAD

    container.upgrade_ledger()  # second start: already at head

    assert _backups() == [copy]
