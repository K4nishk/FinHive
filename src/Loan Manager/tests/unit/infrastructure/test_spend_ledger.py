"""#85 the spend ledger in the shared database: a reservation before each call,
settled after, counted once, and failing closed.

In-memory or file SQLite, real SQL. The two-PROCESS proof is
`tests/integration/test_spend_cap_two_processes.py`.
"""
from __future__ import annotations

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
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from loan_manager.infrastructure.repositories.sqlalchemy_turn_recorder import SqlAlchemyTurnRecorder
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
CAP = Decimal("5")


@pytest.fixture()
def factory():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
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
