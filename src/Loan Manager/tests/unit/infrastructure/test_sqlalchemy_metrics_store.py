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
    with sqlite3.connect(db) as c:
        assert c.execute("select count(*) from metrics_events").fetchone()[0] == 4
        cols = {
            r[1]
            for t in ("metrics_events", "metrics_daily")
            for r in c.execute(f"pragma table_info({t})")
        }
    assert not {"user_message", "text", "content", "borrower_name", "amount"} & cols
    engine.dispose()
