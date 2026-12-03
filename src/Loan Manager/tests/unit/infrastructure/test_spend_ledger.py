"""#85 the spend ledger in the shared database: a reservation before each call,
settled after, counted once, and failing closed.

In-memory or file SQLite, real SQL. The two-PROCESS proof is
`tests/integration/test_spend_cap_two_processes.py`.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from loan_manager.application.agent.llm_port import Completion, Usage
from loan_manager.application.agent.llm_router import (
    SpendCapReachedError,
    SpendLedgerUnavailableError,
)
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.application.interfaces.turn_recorder import TurnRecord
from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
from loan_manager.infrastructure.database.models import Base, SpendLedgerModel
from loan_manager.infrastructure.database.session import (
    configure_sqlite_transactions,
    create_sqlite_engine,
)
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from loan_manager.infrastructure.repositories.sqlalchemy_turn_recorder import SqlAlchemyTurnRecorder
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
CAP = Decimal("5")


@pytest.fixture()
def factory():
    engine = configure_sqlite_transactions(
        create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture()
def meter(factory) -> SqlAlchemySpendMeter:
    return SqlAlchemySpendMeter(factory, now=lambda: NOW)


def _turn(turn_id: str, cost: Decimal | None) -> TurnRecord:
    completion = Completion("ok", (), "stop", "m", Usage(1, 1, 1.0, cost, None))
    return TurnRecord(
        "conv", turn_id, "pv", "q", TurnOutcome.ANSWERED, 1,
        (TraceEvent(TraceKind.FINAL, 1, 6, text="a", outcome=TurnOutcome.ANSWERED),),
        (completion,),
    )


def _rows(factory) -> list[SpendLedgerModel]:
    with factory() as session:
        return list(session.execute(select(SpendLedgerModel)).scalars())


# ── reserve, settle, count ─────────────────────────────────────────────────


def test_a_reservation_counts_toward_the_month_at_once(meter) -> None:
    meter.reserve("t1", Decimal("0.40"), CAP)

    assert meter.month_to_date_usd() == Decimal("0.40")


def test_settling_replaces_the_estimate_with_the_real_cost(meter) -> None:
    reservation = meter.reserve("t1", Decimal("0.40"), CAP)

    meter.settle(reservation, Decimal("0.05"))

    assert meter.month_to_date_usd() == Decimal("0.05")


def test_a_call_that_would_pass_the_cap_is_refused_and_leaves_no_row(meter, factory) -> None:
    meter.reserve("t1", Decimal("4.90"), CAP)

    with pytest.raises(SpendCapReachedError):
        meter.reserve("t2", Decimal("0.20"), CAP)

    assert [r.turn_id for r in _rows(factory)] == ["t1"]


def test_a_call_that_exactly_fills_the_headroom_is_allowed(meter) -> None:
    meter.reserve("t1", Decimal("4.90"), CAP)

    meter.reserve("t2", Decimal("0.10"), CAP)

    assert meter.month_to_date_usd() == Decimal("5.00")


def test_a_turn_recorded_before_the_ledger_existed_still_counts(meter, factory) -> None:
    SqlAlchemyTurnRecorder(factory, now=lambda: NOW).record(_turn("old", Decimal("1.25")))

    assert meter.month_to_date_usd() == Decimal("1.25")
    with pytest.raises(SpendCapReachedError):
        meter.reserve("t1", Decimal("3.80"), CAP)


def test_a_recorded_turn_with_ledger_rows_is_counted_once_from_the_ledger(meter, factory) -> None:
    """The ledger holds the real cost; the recorded row is the same spend."""
    reservation = meter.reserve("t1", Decimal("0.50"), CAP)
    meter.settle(reservation, Decimal("0.30"))
    SqlAlchemyTurnRecorder(factory, now=lambda: NOW).record(_turn("t1", Decimal("0.30")))

    assert meter.month_to_date_usd() == Decimal("0.30")  # not 0.60
    assert meter.recorded_usd() == Decimal("0.30")


def test_a_recorded_turn_with_one_unpriced_call_counts_its_known_cost(meter, factory) -> None:
    """#85 finding 2 end to end: the cost used to be NULL, so this turn read as $0."""
    completions = (
        Completion("a", (), "stop", "m", Usage(1, 1, 1.0, Decimal("1.00"), None)),
        Completion("b", (), "stop", "m", Usage(1, 1, 1.0, None, None)),
    )
    record = TurnRecord(
        "conv", "t9", "pv", "q", TurnOutcome.ANSWERED, 2,
        (TraceEvent(TraceKind.FINAL, 2, 6, text="a", outcome=TurnOutcome.ANSWERED),),
        completions,
    )
    SqlAlchemyTurnRecorder(factory, now=lambda: NOW).record(record)

    assert meter.month_to_date_usd() == Decimal("1.000000")


def test_only_this_months_spend_counts(meter, factory) -> None:
    with factory() as session:
        session.add(
            SpendLedgerModel(
                id="old", turn_id="o", created_at=datetime(2026, 11, 30, 23, 59),
                reserved_usd="9.000000", settled_usd="9.000000",
            )
        )
        session.commit()

    assert meter.month_to_date_usd() == Decimal(0)
    meter.reserve("t1", Decimal("4.00"), CAP)


def test_a_failed_attempt_settled_at_zero_frees_its_headroom(meter) -> None:
    reservation = meter.reserve("t1", Decimal("4.90"), CAP)
    meter.settle(reservation, Decimal(0))

    meter.reserve("t2", Decimal("4.90"), CAP)


def test_ending_a_turn_changes_nothing_in_the_shared_ledger(meter) -> None:
    meter.reserve("t1", Decimal("0.40"), CAP)

    meter.end_turn("t1")

    assert meter.month_to_date_usd() == Decimal("0.40")


# ── threads sharing one file ledger ────────────────────────────────────────


def test_threads_with_their_own_connections_cannot_pass_the_cap(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    meter = SqlAlchemySpendMeter(factory)
    meter.settle(meter.reserve("seed", Decimal("4.90"), CAP), Decimal("4.90"))
    granted: list[int] = []
    gate = threading.Barrier(4)

    def worker() -> None:
        gate.wait()
        for _ in range(10):
            try:
                meter.reserve("t", Decimal("0.01"), CAP)
            except SpendCapReachedError:
                return
            granted.append(1)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(granted) == 10  # exactly the 0.10 of headroom, none lost, none doubled
    assert meter.month_to_date_usd() == Decimal("5.00")
    engine.dispose()


# ── failing closed ─────────────────────────────────────────────────────────


def test_a_ledger_that_cannot_be_written_refuses_the_call_and_never_says_nothing_spent(
    tmp_path: Path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "unmigrated.db")  # no spend_ledger table
    with sqlite3.connect(tmp_path / "unmigrated.db") as c:
        c.execute(
            "CREATE TABLE agent_turns (id VARCHAR(36) PRIMARY KEY, created_at DATETIME, "
            "cost_usd VARCHAR(24))"
        )
    meter = SqlAlchemySpendMeter(sessionmaker(bind=engine, expire_on_commit=False))

    with pytest.raises(SpendLedgerUnavailableError) as info:
        meter.reserve("t1", Decimal("0.01"), CAP)

    assert "agent_turns" not in str(info.value) and "no such table" not in str(info.value)
    engine.dispose()


def test_the_month_to_date_reads_an_unmigrated_ledger_from_the_recorded_turns(
    tmp_path: Path,
) -> None:
    """Lane I's start-up lesson: reading before the migration must neither crash
    nor touch a column the migration adds."""
    path = tmp_path / "legacy.db"
    month = NOW.strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(path) as c:  # an agent_turns table from before #85: no flag column
        c.execute(
            "CREATE TABLE agent_turns (id VARCHAR(36) PRIMARY KEY, conversation_id VARCHAR(36), "
            "user_message_ct BLOB, react_trace_ct BLOB, prompt_tokens INTEGER, "
            "completion_tokens INTEGER, cost_usd VARCHAR(24), latency_ms INTEGER NOT NULL, "
            "model VARCHAR(128), feedback VARCHAR(4), key_version SMALLINT, created_at DATETIME, "
            "prompt_version VARCHAR(64), outcome VARCHAR(32), step_count INTEGER, "
            "finish_reason VARCHAR(32), eval_scores_ct BLOB)"
        )
        c.execute(
            "INSERT INTO agent_turns (id, cost_usd, latency_ms, created_at) VALUES (?, ?, 0, ?)",
            ("legacy", "2.500000", month),
        )
    engine = create_sqlite_engine(path)
    meter = SqlAlchemySpendMeter(
        sessionmaker(bind=engine, expire_on_commit=False), now=lambda: NOW
    )

    assert meter.month_to_date_usd() == Decimal("2.500000")

    upgrade_to_head(engine)  # after the migration the same reading still holds
    assert meter.month_to_date_usd() == Decimal("2.500000")
    meter.reserve("t1", Decimal("1.00"), CAP)
    assert meter.month_to_date_usd() == Decimal("3.500000")
    engine.dispose()


def test_the_app_leaves_the_ledger_table_to_alembic_and_start_up_makes_it(tmp_path: Path) -> None:
    """`create_all` must not race Alembic for it when two processes start at once."""
    from loan_manager.container import Container
    from loan_manager.infrastructure.database.session import DatabaseSession

    DatabaseSession.initialize(tmp_path / "start.db")
    engine = DatabaseSession.get_engine()
    from sqlalchemy import inspect

    assert "spend_ledger" not in inspect(engine).get_table_names()

    Container().upgrade_ledger()

    assert "spend_ledger" in inspect(engine).get_table_names()


# ── #85 review fix B2: the write lock comes from the engine, not from raw SQL ─


def test_the_meter_writes_no_raw_sql_of_its_own() -> None:
    """The repo rule: no raw SQL outside migrations. The lock is the engine's
    `begin` event (session.py) on SQLite and a Core `select` on PostgreSQL."""
    from loan_manager.infrastructure.repositories import sqlalchemy_spend_meter

    source = Path(sqlalchemy_spend_meter.__file__).read_text(encoding="utf-8")

    assert "exec_driver_sql" not in source
    assert re.search(r"(?<![\w])text\(", source) is None  # no sqlalchemy.text() statement


def test_an_engine_without_the_write_lock_hook_refuses_the_call(tmp_path: Path) -> None:
    """If the hook is missing nothing takes the write lock, so the meter must not
    reserve at all (fail towards spending less), never reserve unlocked."""
    engine = create_engine(f"sqlite:///{tmp_path / 'plain.db'}")  # no configure_sqlite_transactions
    Base.metadata.create_all(engine)
    plain = SqlAlchemySpendMeter(sessionmaker(bind=engine, expire_on_commit=False))

    with pytest.raises(SpendLedgerUnavailableError):
        plain.reserve("t1", Decimal("0.01"), CAP)

    assert plain.month_to_date_usd() == Decimal(0)
    engine.dispose()


def test_only_the_ledger_asks_for_the_write_lock(tmp_path: Path) -> None:
    """The hook must leave every other session on the engine as it was."""
    from sqlalchemy import event

    engine = create_sqlite_engine(tmp_path / "hook.db")
    Base.metadata.create_all(engine)
    seen: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def note(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        if statement.startswith("BEGIN"):
            seen.append(statement)

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:  # an ordinary write
        session.add(SpendLedgerModel(
            id="x", turn_id="t", created_at=NOW.replace(tzinfo=None), reserved_usd="0.1",
        ))
        session.commit()
    assert seen == []

    SqlAlchemySpendMeter(factory).reserve("t1", Decimal("0.01"), CAP)

    assert seen == ["BEGIN IMMEDIATE"]
    engine.dispose()


def test_on_postgresql_the_lock_is_a_core_select_not_a_text_statement() -> None:
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.sql.elements import TextClause

    class Dialect:
        name = "postgresql"

    class Bind:
        dialect = Dialect()

    class Connection:
        dialect = Dialect()

        def __init__(self, sink) -> None:
            self.sink = sink

        def execute(self, statement, *args):
            self.sink.append(statement)

    class FakeSession:
        def __init__(self) -> None:
            self.statements: list = []

        def get_bind(self):
            return Bind()

        def connection(self, **kwargs):
            return Connection(self.statements)

        def execute(self, statement, *args):
            self.statements.append(statement)

    session = FakeSession()

    SqlAlchemySpendMeter._take_write_lock(session)  # type: ignore[arg-type]

    (statement,) = session.statements
    assert not isinstance(statement, TextClause)
    assert "pg_advisory_xact_lock" in str(statement.compile(dialect=postgresql.dialect()))


def test_a_reservation_inside_an_open_transaction_is_refused_not_run_unlocked(factory) -> None:
    """On one connection a transaction that is already open cannot be upgraded to
    hold the write lock from its start (review N3). Refuse, so the check and the
    write are never made without the lock."""
    meter = SqlAlchemySpendMeter(factory)
    with factory() as session:
        session.add(SpendLedgerModel(
            id="x", turn_id="t", created_at=NOW.replace(tzinfo=None), reserved_usd="0.1",
        ))
        session.flush()  # a write is open on the shared connection

        with pytest.raises(SpendLedgerUnavailableError):
            meter.reserve("t1", Decimal("0.01"), CAP)

        session.rollback()
