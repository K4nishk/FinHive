"""Lane I: the local metrics store: writes, 90-day retention, no NPI at rest."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from loan_manager.application.agent.llm_port import Completion, Usage
from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.application.interfaces.turn_recorder import TurnRecord
from loan_manager.infrastructure.database.models import (
    AgentTurnModel,
    Base,
    MetricsDailyModel,
    MetricsEventModel,
)
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
    SqlAlchemyMetricsStore,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from tests.sqlite_support import committed_connection

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


@pytest.fixture()
def factory():
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    yield sessionmaker(bind=eng, expire_on_commit=False)
    eng.dispose()


@pytest.fixture()
def store(factory):
    return SqlAlchemyMetricsStore(factory, now=lambda: NOW)


def _record(
    cost=Decimal("0.0020"), model="m/one", user_text="extend Anil Kumar 150000"
) -> TurnRecord:
    usage = Usage(
        prompt_tokens=100, completion_tokens=10, latency_ms=41.6, cost_usd=cost, price_version=None
    )
    comp = Completion(
        content="Anil Kumar owes 150000",
        tool_calls=(),
        finish_reason="stop",
        model=model,
        usage=usage,
    )
    return TurnRecord(
        conversation_id="c",
        turn_id="t",
        prompt_version="pv",
        user_text=user_text,
        outcome=TurnOutcome.ANSWERED,
        step_count=2,
        events=(),
        completions=(comp, comp),
        latency_ms=900,
    )


def _events(factory):
    with factory() as s:
        return s.query(MetricsEventModel).order_by(MetricsEventModel.id).all()


def test_use_case_event_round_trip(store, factory) -> None:
    store.record_use_case("ApproveReport", 12, "error", "RuntimeError")
    (e,) = _events(factory)
    assert (e.kind, e.name, e.duration_ms, e.outcome, e.error_type) == (
        "use_case",
        "ApproveReport",
        12,
        "error",
        "RuntimeError",
    )
    assert e.at == datetime(2026, 12, 2, 10, 0)


def test_agent_turn_records_one_turn_event_and_one_event_per_model_call(store, factory) -> None:
    store.record_agent_turn(_record())
    turn, *calls = _events(factory)
    assert (turn.kind, turn.duration_ms, turn.outcome, turn.steps) == (
        "agent_turn",
        900,
        "answered",
        2,
    )
    assert (turn.prompt_tokens, turn.completion_tokens, turn.model_calls) == (200, 20, 2)
    assert Decimal(turn.cost_usd) == Decimal("0.0040") and turn.unpriced_calls == 0
    assert [(c.kind, c.name, c.duration_ms) for c in calls] == [("model_call", "m/one", 42)] * 2


def test_unpriced_turn_keeps_cost_unknown_not_zero(store, factory) -> None:
    store.record_agent_turn(_record(cost=None))
    turn = _events(factory)[0]
    assert turn.cost_usd is None and turn.unpriced_calls == 2


def test_a_failing_write_never_raises_and_logs_the_type_only(caplog) -> None:
    def broken():
        raise OSError("Anil Kumar 150000")

    store = SqlAlchemyMetricsStore(broken, now=lambda: NOW)
    with caplog.at_level(logging.WARNING):
        store.record_use_case("X", 1, "ok")
        store.record_agent_turn(_record())
    assert store.failure_count == 2
    assert "OSError" in caplog.text and "Anil" not in caplog.text


def test_retention_folds_events_older_than_90_days_into_daily_totals(store, factory) -> None:
    old_day = (NOW - timedelta(days=120)).replace(tzinfo=None)
    with factory() as s:
        for ms in (10, 30):
            s.add(
                MetricsEventModel(
                    at=old_day, kind="use_case", name="A", duration_ms=ms, outcome="ok"
                )
            )
        s.add(
            MetricsEventModel(
                at=old_day,
                kind="agent_turn",
                name="agent_turn",
                duration_ms=500,
                outcome="answered",
                steps=3,
                prompt_tokens=7,
                completion_tokens=2,
                cost_usd="0.0100",
            )
        )
        s.add(
            MetricsEventModel(
                at=(NOW - timedelta(days=89)).replace(tzinfo=None),
                kind="use_case",
                name="A",
                duration_ms=5,
                outcome="ok",
            )
        )
        s.commit()
    assert store.prune() == 3
    with factory() as s:
        raw = s.query(MetricsEventModel).all()
        daily = {(d.kind, d.name, d.outcome): d for d in s.query(MetricsDailyModel).all()}
    assert [(r.name, r.duration_ms) for r in raw] == [("A", 5)]  # the 89-day-old event stays
    a = daily[("use_case", "A", "ok")]
    assert (a.calls, a.total_ms, a.max_ms) == (2, 40, 30) and a.day == old_day.date()
    t = daily[("agent_turn", "agent_turn", "answered")]
    assert (t.calls, t.steps, t.prompt_tokens, Decimal(t.cost_usd)) == (1, 3, 7, Decimal("0.0100"))


def test_retention_is_idempotent_and_adds_to_an_existing_day(store, factory) -> None:
    old_day = (NOW - timedelta(days=100)).replace(tzinfo=None)

    def add(ms):
        with factory() as s:
            s.add(
                MetricsEventModel(
                    at=old_day, kind="use_case", name="A", duration_ms=ms, outcome="ok"
                )
            )
            s.commit()

    add(10)
    assert store.prune() == 1
    assert store.prune() == 0
    add(20)
    assert store.prune() == 1
    with factory() as s:
        (d,) = s.query(MetricsDailyModel).all()
    assert (d.calls, d.total_ms, d.max_ms) == (2, 30, 20)


def test_feedback_counts_thumbs_since_a_date(store, factory) -> None:
    def turn(i, fb, days_ago):
        return AgentTurnModel(
            id=f"t{i}",
            conversation_id="c",
            user_message="x",
            react_trace={"events": []},
            latency_ms=1,
            key_version=1,
            prompt_version="p",
            outcome="answered",
            step_count=1,
            feedback=fb,
            created_at=(NOW - timedelta(days=days_ago)).replace(tzinfo=None),
        )

    with factory() as s:
        s.add_all(
            [
                turn(1, "up", 1),
                turn(2, "up", 2),
                turn(3, "down", 3),
                turn(4, None, 1),
                turn(5, "up", 30),
            ]
        )
        s.commit()
    got = store.feedback_counts((NOW - timedelta(days=7)).replace(tzinfo=None))
    assert (got.up, got.down) == (2, 1)


def test_raw_scan_of_a_wal_database_finds_no_name_or_amount(tmp_path: Path) -> None:
    db = tmp_path / "metrics.db"
    engine = create_sqlite_engine(db)
    Base.metadata.create_all(engine)
    store = SqlAlchemyMetricsStore(
        sessionmaker(bind=engine, expire_on_commit=False), now=lambda: NOW
    )
    # the exception text, the user's words and the model's answer all carry NPI
    store.record_use_case("ApproveReport", 5, "error", "RuntimeError")
    store.record_agent_turn(_record(model="m/one", user_text="extend Anil Kumar 150000"))
    old = (NOW - timedelta(days=200)).replace(tzinfo=None)
    with sessionmaker(bind=engine)() as s:
        s.add(MetricsEventModel(at=old, kind="use_case", name="X", duration_ms=1, outcome="ok"))
        s.commit()
    store.prune()
    wal = Path(str(db) + "-wal")
    assert wal.exists(), "the scan must cover the -wal file"
    raw = db.read_bytes() + wal.read_bytes()
    for needle in (b"Anil", b"Kumar", b"150000", b"1,50,000"):
        assert needle not in raw
    # and the tables that hold events are counted and named only
    with committed_connection(db) as c:
        assert c.execute("select count(*) from metrics_events").fetchone()[0] == 4
        cols = {
            r[1]
            for t in ("metrics_events", "metrics_daily")
            for r in c.execute(f"pragma table_info({t})")
        }
    assert not {"user_message", "text", "content", "borrower_name", "amount"} & cols
    engine.dispose()


def _file_engine(tmp_path: Path):
    engine = create_sqlite_engine(tmp_path / "bg.db")
    Base.metadata.create_all(engine)
    return engine


def test_a_locked_ledger_does_not_slow_a_timed_call(tmp_path: Path) -> None:
    import time

    from loan_manager.application.health_metrics import (
        instrument_use_cases,
        uninstall_use_case_timing,
    )

    class Reader:
        def execute(self):
            return 1

    engine = _file_engine(tmp_path)
    store = SqlAlchemyMetricsStore(
        sessionmaker(bind=engine, expire_on_commit=False), now=lambda: NOW, background=True
    )
    holder = sqlite3.connect(tmp_path / "bg.db", isolation_level=None, timeout=0)
    holder.execute("BEGIN IMMEDIATE")  # another process holds the write lock
    instrument_use_cases(store, [(Reader, "execute")])
    try:
        started = time.perf_counter()
        for _ in range(5):
            assert Reader().execute() == 1
        elapsed = time.perf_counter() - started
    finally:
        uninstall_use_case_timing()
    assert elapsed < 0.25, f"timed calls took {elapsed:.2f}s behind a held write lock"
    holder.execute("ROLLBACK")
    holder.close()
    store.flush()
    with sessionmaker(bind=engine)() as s:
        assert s.query(MetricsEventModel).count() == 5
    assert store.close()  # the writer first ...
    engine.dispose()  # ... then the engine


def test_a_full_queue_drops_and_counts(tmp_path: Path) -> None:
    import threading

    gate = threading.Event()
    engine = _file_engine(tmp_path)
    real = sessionmaker(bind=engine, expire_on_commit=False)

    def blocked():
        gate.wait(5)
        return real()

    store = SqlAlchemyMetricsStore(blocked, now=lambda: NOW, background=True, queue_size=2)
    for i in range(10):
        store.record_use_case("A", i, "ok")
    assert store.dropped_count >= 6
    gate.set()
    store.flush()
    assert store.close()  # the writer first ...
    engine.dispose()  # ... then the engine


def test_a_second_prune_during_the_first_cannot_fold_the_same_rows_again(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 0.2})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    old = (NOW - timedelta(days=200)).replace(tzinfo=None)
    with factory() as s:
        s.add_all(
            MetricsEventModel(at=old, kind="use_case", name="A", duration_ms=5, outcome="ok")
            for _ in range(3)
        )
        s.commit()

    inner = SqlAlchemyMetricsStore(factory, now=lambda: NOW)
    fired = []

    def racing_factory():
        session = factory()
        real = session.get

        def get(*a, **k):
            if not fired:  # first prune has read its rows and is about to fold them
                fired.append(1)
                inner.prune()  # a second prune runs in the middle of the first
            return real(*a, **k)

        session.get = get
        return session

    SqlAlchemyMetricsStore(racing_factory, now=lambda: NOW).prune()
    with factory() as s:
        assert sum(d.calls for d in s.query(MetricsDailyModel).all()) == 3
    engine.dispose()


# ── #85, lane I's debt: the fallback rate and the tool-call latency ────────


def test_a_model_call_that_fell_back_is_stored_as_a_fallback(store, factory) -> None:
    from dataclasses import replace

    store.record_agent_turn(replace(_record(), fell_back=(False, True)))

    calls = [e for e in _events(factory) if e.kind == "model_call"]
    assert [c.outcome for c in calls] == ["ok", "fallback"]
    # the rate is then the share of model_call events with that outcome: 1 of 2
    assert sum(c.outcome == "fallback" for c in calls) / len(calls) == 0.5


def test_a_turn_that_did_not_record_its_fallbacks_stores_none_as_such(store, factory) -> None:
    store.record_agent_turn(_record())  # fell_back left empty: not recorded

    calls = [e for e in _events(factory) if e.kind == "model_call"]
    assert [c.outcome for c in calls] == ["ok", "ok"]


def test_each_tool_handler_run_is_stored_with_its_latency(store, factory) -> None:
    from dataclasses import replace

    from loan_manager.application.interfaces.turn_recorder import ToolTiming

    record = replace(
        _record(),
        tool_timings=(ToolTiming("query_securities", 12.4), ToolTiming("format_inr", 0.6)),
    )

    store.record_agent_turn(record)

    tools = [e for e in _events(factory) if e.kind == "tool_call"]
    assert [(t.name, t.duration_ms, t.outcome) for t in tools] == [
        ("query_securities", 12, "ok"), ("format_inr", 1, "ok"),
    ]


def test_the_stored_tool_and_fallback_events_hold_no_name_or_amount(store, factory) -> None:
    from dataclasses import replace

    from loan_manager.application.interfaces.turn_recorder import ToolTiming

    store.record_agent_turn(
        replace(
            _record(), fell_back=(True, False), tool_timings=(ToolTiming("query_securities", 3.0),)
        )
    )

    with factory() as s:
        dump = repr([vars(e) for e in s.query(MetricsEventModel).all()])
    assert "Anil" not in dump and "150000" not in dump
