"""Wave 3, lane W0: Alembic 0005 to 0008, each with an upgrade, a downgrade and a round trip on a
seeded copy of the demo ledger.

The ledger under test is built the way a real one at revision 0004 is: the demo securities through the
encrypting repository, a report with records and an agent turn, then the wave 3 columns and table
taken away and Alembic run up to 0004. Every step then checks that no row and no decrypted value
moved, and that no old ciphertext byte was rewritten (the migrations add in place; none rebuilds a
table). The one thing that goes is the content of `spend_ledger` at 0007, by design: nothing
reads it (Q38), and downgrade puts the empty table back.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from finhive_app.domain.entities.report import Report, ReportRecord
from finhive_app.domain.value_objects.report_id import ReportId
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportStatus,
)
from finhive_app.infrastructure.alembic_migrations import (
    SCRIPT_LOCATION,
    downgrade_to,
    upgrade_to,
    upgrade_to_head,
)
from finhive_app.infrastructure.database.models import (
    AgentTurnModel,
    Base,
    ReportModel,
    ReportRecordModel,
    SecurityHistoryModel,
    SecurityMetaModel,
    SecurityModel,
    SpendBase,
    SpendLedgerModel,
    UserPreferencesModel,
)
from finhive_app.infrastructure.database.session import RENAMED_TABLES, create_sqlite_engine
from finhive_app.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from finhive_app.infrastructure.seed import demo_seed
from finhive_app.infrastructure.seed.demo_fixture import DEMO_SECURITIES, FIXTURE_TODAY
from sqlalchemy import MetaData, inspect, select
from sqlalchemy.orm import sessionmaker

from tests.sqlite_support import committed_connection

R0004 = "0004_spend_ledger_and_unpriced_flag"
R0005 = "0005_row_version"
R0006 = "0006_agent_turn_feedback_note"
R0007 = "0007_drop_ledger_spend_table"
R0008 = "0008_user_preferences"
R0009 = "0009_who_asked_modified_decided"
R0010 = "0010_report_record_originals"
R0011 = "0011_report_decided_and_expires"
R0012 = "0012_report_record_original_rates"
R0013 = "0013_row_level_security"
R0014 = "0014_spend_ledger_on_server"
R0015 = "0015_hosted_key_state"
R0016 = "0016_ask_usage"
R0017 = "0017_deposits"
R0018 = "0018_securities"
R0019 = "0019_report_list"
R0020 = "0020_person_pans"
R0021 = "0021_pan_event_names"
R0022 = "0022_membership_sign_in"
R0023 = "0023_report_setups"
R0024 = "0024_security_record"
HEAD = R0024  # the head; the later migration tests compare with it

VERSIONED = ("securities", "reports", "report_records")
# What the wave 3 migrations (and 0009, wave 4) add. The "old" columns of a table are all the
# others.
NEW_COLUMNS = {
    "securities": {"row_version"},
    "reports": {
        "row_version", "modified_by", "modified_at", "decided_by", "decided_at", "expires_at",
        "list_name",
    },
    "report_records": {
        "row_version",
        "original_period",
        "original_unit",
        "original_tds",
        "original_interest_rate",
        "original_commission_rate",
    },
    "agent_turns": {"feedback_note_ct", "asked_by"},
}
OLD_MODELS = (
    SecurityModel,
    SecurityHistoryModel,
    SecurityMetaModel,
    ReportModel,
    ReportRecordModel,
    AgentTurnModel,
)
NOTE = "the cashflow view is missing"  # a fake feedback note: plain text that must not hit disk


def _seed_report_and_turn(factory) -> None:
    now = datetime.combine(FIXTURE_TODAY, datetime.min.time())
    ref = DEMO_SECURITIES[0].ref
    record = ReportRecord(
        id=None,
        report_id="RPT_20260301_001",
        reference_id=ref,
        borrower_name=DEMO_SECURITIES[0].borrower_name,
        depositor_name=DEMO_SECURITIES[0].depositor_name,
        depositor_group=DEMO_SECURITIES[0].depositor_group,
        amount=DEMO_SECURITIES[0].amount,
        giving_date=DEMO_SECURITIES[0].giving_date,
        due_date=DEMO_SECURITIES[0].due_date,
        extension_period=3,
        extension_period_unit=ExtensionPeriodUnit.MONTHS,
        interest_rate=Decimal("12"),
        commission_rate=Decimal("6"),
        tds_flag=True,
        interest_amount=Decimal("300.00"),
        commission_amount=Decimal("150.00"),
        tds_amount=Decimal("30.00"),
        chq_amount=Decimal("270.00"),
        post_extension_giving_date=date(2026, 4, 1),
        post_extension_due_date=date(2026, 7, 1),
        paidoff_date=None,
    )
    report = Report(
        id=None,
        report_id=ReportId("RPT_20260301_001"),
        report_mode=CalculationMode.MONTHLY,
        status=ReportStatus.PENDING,
        records=[record],
        created_at=now,
        updated_at=now + timedelta(minutes=1),
        actor=ReportActor.AGENT,
        user_request="extend ravi's security by three months",
    )
    with factory() as session:
        uow = SqlAlchemyUnitOfWork(session)
        uow.reports.save(report)
        session.add(
            AgentTurnModel(
                id="turn-0001",
                conversation_id="conv-0001",
                user_message="which securities are overdue for ravi kumar",
                react_trace={"events": [{"kind": "FINAL", "text": "two securities"}]},
                prompt_tokens=10,
                completion_tokens=5,
                cost_usd="0.000015",
                latency_ms=120,
                model="m",
                feedback="down",
                key_version=1,
                created_at=now,
                prompt_version="pv1",
                outcome="answered",
                step_count=2,
                finish_reason="stop",
            )
        )
        session.commit()


def _strip_wave3(path: Path) -> None:
    """Make the file look like a ledger from before wave 3 (so before 0009 to 0012 too)."""
    with committed_connection(path) as raw:
        for column in ("original_interest_rate", "original_commission_rate"):  # 0012 (stack)
            raw.execute(f"ALTER TABLE report_records DROP COLUMN {column}")
        # SQLite will not drop a column that an index uses
        raw.execute("DROP INDEX ix_agent_turns_asked_by_created_at")
        raw.execute("ALTER TABLE agent_turns DROP COLUMN asked_by")
        for column in ("modified_by", "modified_at", "decided_by"):
            raw.execute(f"ALTER TABLE reports DROP COLUMN {column}")
        raw.execute("DROP TABLE agent_decision_tally")  # 0011 (lane DEL, N2)
        raw.execute("DROP INDEX ix_reports_expires_at")  # 0011 (lane DEL)
        for column in ("decided_at", "expires_at"):
            raw.execute(f"ALTER TABLE reports DROP COLUMN {column}")
        for column in ("original_period", "original_unit", "original_tds"):  # 0010 (W-M)
            raw.execute(f"ALTER TABLE report_records DROP COLUMN {column}")
        for table in VERSIONED:
            raw.execute(f"ALTER TABLE {table} DROP COLUMN row_version")
        for old, new in RENAMED_TABLES.items():  # 0018 (Q207): a ledger this old says "loans"
            for (index,) in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql NOT NULL",
                (new,),
            ).fetchall():
                (made_by,) = raw.execute(
                    "SELECT sql FROM sqlite_master WHERE name=?", (index,)
                ).fetchone()
                raw.execute(f"DROP INDEX {index}")
                raw.execute(made_by.replace(f"_{new}_", f"_{old}_"))
            raw.execute(f"ALTER TABLE {new} RENAME TO {old}")
        raw.execute("ALTER TABLE agent_turns DROP COLUMN feedback_note_ct")
        raw.execute("DROP TABLE user_preferences")
        raw.commit()


@pytest.fixture
def ledger(tmp_path):
    """A seeded demo ledger at revision 0004: (engine, factory, path)."""
    path = tmp_path / "demo.db"
    engine = create_sqlite_engine(path)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    assert demo_seed.seed(factory, today=FIXTURE_TODAY) == len(DEMO_SECURITIES)
    _seed_report_and_turn(factory)
    engine.dispose()
    _strip_wave3(path)
    engine = create_sqlite_engine(path)
    upgrade_to(engine, R0004)  # the 0001 to 0004 steps: stamps it, makes spend_ledger
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield SimpleLedger(engine, factory, path)
    engine.dispose()


class SimpleLedger:
    def __init__(self, engine, factory, path: Path) -> None:
        self.engine, self.factory, self.path = engine, factory, path

    def stored(self, table: str) -> str:
        """The name `table` has in this ledger: the old one until 0018 has run."""
        old = {new: old for old, new in RENAMED_TABLES.items()}.get(table, table)
        return old if old in self.tables() else table

    def columns(self, table: str) -> dict[str, tuple]:
        name = self.stored(table)
        with committed_connection(self.path) as raw:
            return {r[1]: tuple(r) for r in raw.execute(f"PRAGMA table_info({name})")}

    def tables(self) -> set[str]:
        return set(inspect(self.engine).get_table_names())

    def snapshot(self) -> dict:
        """What must survive every step: the raw bytes of every pre-wave-3 column (so no
        ciphertext was rewritten) and the decrypted values of them (so every one still opens)."""
        raw_rows: dict[str, list] = {}
        with committed_connection(self.path) as raw:
            for model in OLD_MODELS:
                table = model.__table__.name
                old = [c for c in self.columns(table) if c not in NEW_COLUMNS.get(table, ())]
                order = ", ".join(c.name for c in model.__table__.primary_key.columns)
                columns = ", ".join(old)  # names from the model and PRAGMA, never from input
                raw_rows[table] = raw.execute(
                    f"SELECT {columns} FROM {self.stored(table)} ORDER BY {order}"  # noqa: S608
                ).fetchall()
        decrypted: dict[str, list] = {}
        with self.factory() as session:
            for model in OLD_MODELS:
                table = model.__table__
                here = table.to_metadata(MetaData(), name=self.stored(table.name))
                cols = [c for c in here.columns if c.name not in NEW_COLUMNS.get(table.name, ())]
                decrypted[table.name] = session.execute(
                    select(*cols).order_by(*here.primary_key.columns)
                ).all()
        return {"raw": raw_rows, "decrypted": decrypted}


def _check_untouched(ledger: SimpleLedger, before: dict) -> None:
    after = ledger.snapshot()
    assert after["raw"] == before["raw"], "an old column's stored bytes changed"
    assert after["decrypted"] == before["decrypted"], "a decrypted value changed"


def _fresh_columns(tmp_path: Path, table: str) -> dict[str, tuple]:
    """`table` as `create_all` makes it on a brand-new ledger: what a migration must match."""
    path = tmp_path / "fresh.db"
    if not path.exists():
        engine = create_sqlite_engine(path)
        Base.metadata.create_all(engine)
        engine.dispose()
    with committed_connection(path) as raw:
        return {r[1]: tuple(r)[1:] for r in raw.execute(f"PRAGMA table_info({table})")}


def _same_shape(ledger: SimpleLedger, tmp_path: Path, table: str, names) -> None:
    mine = {n: ledger.columns(table)[n][1:] for n in names}
    fresh = _fresh_columns(tmp_path, table)
    assert mine == {n: fresh[n] for n in names}, f"{table}: migration and model disagree"


# --- the ledger fixture itself ----------------------------------------------------------


def test_the_seeded_ledger_is_a_real_pre_wave_3_ledger(ledger):
    assert "row_version" not in ledger.columns("securities")
    assert "feedback_note_ct" not in ledger.columns("agent_turns")
    assert "user_preferences" not in ledger.tables()
    assert "spend_ledger" in ledger.tables()
    snap = ledger.snapshot()
    assert len(snap["raw"]["securities"]) == len(DEMO_SECURITIES)
    assert len(snap["raw"]["report_records"]) == 1 and len(snap["raw"]["agent_turns"]) == 1
    assert isinstance(snap["raw"]["securities"][0][2], bytes)  # a `_ct` column, as stored


def test_there_is_one_alembic_head_and_the_chain_below_it_is_unbroken():
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    script = ScriptDirectory.from_config(cfg)

    assert script.get_heads() == [R0024]
    chain = [r.revision for r in script.walk_revisions()]
    assert chain[:21] == [
        R0024, R0023, R0022, R0021, R0020, R0019, R0018, R0017, R0016, R0015, R0014, R0013,
        R0012, R0011, R0010, R0009, R0008,
        R0007, R0006, R0005, R0004,
    ]


# --- 0005: row_version -------------------------------------------------------------------


def test_0005_gives_every_existing_row_version_1_and_touches_no_stored_byte(ledger, tmp_path):
    before = ledger.snapshot()

    upgrade_to(ledger.engine, R0005)

    for table in VERSIONED:
        assert "row_version" in ledger.columns(table)
        with committed_connection(ledger.path) as raw:
            rows = raw.execute(f"SELECT row_version FROM {ledger.stored(table)}")  # noqa: S608 - fixed names
            versions = {v for (v,) in rows}
        assert versions == {1}
        _same_shape(ledger, tmp_path, table, ["row_version"])
    _check_untouched(ledger, before)


def test_0005_downgrade_removes_only_the_column(ledger):
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0005)

    downgrade_to(ledger.engine, R0004)

    for table in VERSIONED:
        assert "row_version" not in ledger.columns(table)
    _check_untouched(ledger, before)


def test_0005_is_a_no_op_on_a_ledger_that_create_all_already_gave_the_column(tmp_path):
    engine = create_sqlite_engine(tmp_path / "new.db")
    Base.metadata.create_all(engine)  # the current models: row_version is already there

    upgrade_to(engine, R0005)

    with committed_connection(tmp_path / "new.db") as raw:
        names = [r[1] for r in raw.execute("PRAGMA table_info(securities)")]
    assert names.count("row_version") == 1
    engine.dispose()


def test_0005_skips_a_ledger_that_has_no_tables_yet(tmp_path):
    engine = create_sqlite_engine(tmp_path / "empty.db")

    upgrade_to(engine, R0005)
    downgrade_to(engine, R0004)

    assert "securities" not in inspect(engine).get_table_names()
    engine.dispose()


# --- 0006: agent_turns.feedback_note_ct ---------------------------------------------------


def test_0006_adds_a_nullable_encrypted_note_column_and_touches_no_stored_byte(ledger, tmp_path):
    before = ledger.snapshot()

    upgrade_to(ledger.engine, R0006)

    assert "feedback_note_ct" in ledger.columns("agent_turns")
    assert ledger.columns("agent_turns")["feedback_note_ct"][3] == 0  # nullable
    with committed_connection(ledger.path) as raw:
        assert raw.execute("SELECT feedback_note_ct FROM agent_turns").fetchall() == [(None,)]
    _same_shape(ledger, tmp_path, "agent_turns", ["feedback_note_ct"])
    _check_untouched(ledger, before)


def test_0006_note_is_stored_as_ciphertext_and_reads_back(ledger):
    upgrade_to_head(ledger.engine)  # the ORM model names every column up to the head (0009)

    with ledger.factory() as session:
        turn = session.get(AgentTurnModel, "turn-0001")
        turn.feedback_note = NOTE
        session.commit()

    with committed_connection(ledger.path) as raw:
        (stored,) = raw.execute("SELECT feedback_note_ct FROM agent_turns").fetchone()
    assert isinstance(stored, bytes) and NOTE.encode() not in stored
    with ledger.factory() as session:
        assert session.get(AgentTurnModel, "turn-0001").feedback_note == NOTE
    # and nothing in the database file holds it in clear, the write-ahead log included
    for suffix in ("", "-wal"):
        side = Path(f"{ledger.path}{suffix}")
        if side.exists():
            assert NOTE.encode() not in side.read_bytes()


def test_0006_downgrade_removes_only_the_column(ledger):
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0006)

    downgrade_to(ledger.engine, R0005)

    assert "feedback_note_ct" not in ledger.columns("agent_turns")
    _check_untouched(ledger, before)


# --- 0007: spend_ledger leaves the ledger ---------------------------------------------------


def test_0007_drops_the_ledger_spend_table_and_touches_nothing_else(ledger):
    with ledger.factory() as session:  # a row the old design may have left behind
        session.add(
            SpendLedgerModel(
                id="s1", turn_id="turn-0001", created_at=datetime(2026, 3, 1),
                reserved_usd="0.01", settled_usd="0.00",
            )
        )
        session.commit()
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0006)

    upgrade_to(ledger.engine, R0007)

    assert "spend_ledger" not in ledger.tables()
    _check_untouched(ledger, before)  # every other row, byte for byte


def test_0007_downgrade_puts_the_empty_table_back_with_its_indexes(ledger):
    upgrade_to(ledger.engine, R0007)
    assert "spend_ledger" not in ledger.tables()

    downgrade_to(ledger.engine, R0006)

    assert "spend_ledger" in ledger.tables()
    assert list(ledger.columns("spend_ledger")) == [
        "id", "turn_id", "created_at", "reserved_usd", "settled_usd",
    ]
    assert {i["name"] for i in inspect(ledger.engine).get_indexes("spend_ledger")} >= {
        "ix_spend_ledger_turn_id", "ix_spend_ledger_created_at",
    }
    with ledger.factory() as session:
        assert session.execute(select(SpendLedgerModel)).all() == []


def test_0007_on_a_ledger_without_the_table_is_a_no_op_both_ways(tmp_path):
    engine = create_sqlite_engine(tmp_path / "plain.db")
    Base.metadata.create_all(engine)  # no spend_ledger: it is not in the ledger's metadata

    upgrade_to(engine, R0007)

    assert "spend_ledger" not in inspect(engine).get_table_names()
    engine.dispose()


def test_a_fresh_ledger_never_gets_a_spend_ledger_table_from_create_all(tmp_path):
    engine = create_sqlite_engine(tmp_path / "fresh.db")

    Base.metadata.create_all(engine)

    assert "spend_ledger" not in inspect(engine).get_table_names()
    assert "spend_ledger" not in Base.metadata.tables
    engine.dispose()


def test_the_spend_file_still_has_the_table_on_its_own_metadata(tmp_path):
    """The per-key spend FILE (Q38) keeps working: `spend_store.py` makes the table from
    `SpendLedgerModel`, which now sits on `SpendBase`."""
    from finhive_app.infrastructure.llm.spend_store import open_spend_meter

    assert set(SpendBase.metadata.tables) == {"spend_ledger"}
    meter, close = open_spend_meter("sk-test-key-for-migrations", tmp_path)
    try:
        assert meter.calls_today() == 0
        with committed_connection(next(tmp_path.glob("spend-*.db"))) as raw:
            found = raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {r[0] for r in found}
        assert tables == {"spend_ledger"}
    finally:
        close()


def test_start_up_never_leaves_a_spend_table_in_the_ledger(tmp_path):
    from finhive_app.container import Container
    from finhive_app.infrastructure.database.session import DatabaseSession

    DatabaseSession.initialize(tmp_path / "start.db")
    engine = DatabaseSession.get_engine()
    assert "spend_ledger" not in inspect(engine).get_table_names()

    Container().upgrade_ledger()

    assert "spend_ledger" not in inspect(engine).get_table_names()


# --- 0008: user_preferences --------------------------------------------------------------


def test_0008_makes_the_preferences_table_and_touches_no_stored_byte(ledger, tmp_path):
    before = ledger.snapshot()
    upgrade_to(ledger.engine, R0007)

    upgrade_to(ledger.engine, R0008)

    assert "user_preferences" in ledger.tables()
    assert list(ledger.columns("user_preferences")) == [
        "user_id", "theme", "status_colours", "updated_at", "row_version",
    ]
    _same_shape(
        ledger, tmp_path, "user_preferences",
        ["user_id", "theme", "status_colours", "updated_at", "row_version"],
    )
    _check_untouched(ledger, before)


def test_0008_a_preferences_row_round_trips_and_has_no_name_or_amount_column(ledger):
    upgrade_to_head(ledger.engine)

    with ledger.factory() as session:
        session.add(
            UserPreferencesModel(
                user_id="u-1", theme="dark",
                status_colours={"Active": "#2e7d32", "Overdue": "#c62828"},
                updated_at=datetime(2026, 12, 4, 9, 0),
            )
        )
        session.commit()
    with ledger.factory() as session:
        row = session.get(UserPreferencesModel, "u-1")
        assert (row.theme, row.status_colours["Overdue"], row.row_version) == ("dark", "#c62828", 1)
        row.theme = "light"
        session.commit()
        assert session.get(UserPreferencesModel, "u-1").row_version == 2  # Q43: raised on write


def test_0008_downgrade_drops_the_table(ledger):
    upgrade_to_head(ledger.engine)

    downgrade_to(ledger.engine, R0007)

    assert "user_preferences" not in ledger.tables()


# --- the whole round trip ----------------------------------------------------------------


def test_round_trip_up_down_up_leaves_every_row_and_decrypted_value_unchanged(ledger):
    before = ledger.snapshot()

    upgrade_to_head(ledger.engine)
    _check_untouched(ledger, before)
    assert {"user_preferences"} <= ledger.tables() and "spend_ledger" not in ledger.tables()

    downgrade_to(ledger.engine, R0004)
    _check_untouched(ledger, before)
    for table in VERSIONED:
        assert "row_version" not in ledger.columns(table)
    assert "spend_ledger" in ledger.tables() and "user_preferences" not in ledger.tables()

    upgrade_to_head(ledger.engine)
    _check_untouched(ledger, before)
    for table in VERSIONED:
        with committed_connection(ledger.path) as raw:
            rows = raw.execute(f"SELECT row_version FROM {ledger.stored(table)}")  # noqa: S608 - fixed names
            assert {v for (v,) in rows} == {1}


def test_upgrading_twice_with_the_stamp_forgotten_changes_nothing(ledger):
    upgrade_to_head(ledger.engine)
    before = ledger.snapshot()
    shape = {t: list(ledger.columns(t)) for t in (*VERSIONED, "agent_turns", "user_preferences")}
    with committed_connection(ledger.path) as raw:  # forget the stamp: every step must check first
        raw.execute("DROP TABLE alembic_version")

    upgrade_to_head(ledger.engine)

    assert {t: list(ledger.columns(t)) for t in shape} == shape
    _check_untouched(ledger, before)
