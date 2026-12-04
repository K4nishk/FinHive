"""Wave 3, lane W-F (Q40): the thumbs and the encrypted note on `agent_turns`, the owner check,
and the month read, over an in-memory ledger."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.application.interfaces.identity import Principal, Role
from loan_manager.application.interfaces.turn_feedback import Rating
from loan_manager.application.interfaces.turn_recorder import TurnRecord
from loan_manager.application.use_cases.agent.record_answer_feedback import (
    RecordAnswerFeedback,
    TurnNotFoundError,
)
from loan_manager.infrastructure.database.models import AgentTurnModel, Base
from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
    SqlAlchemyMetricsStore,
)
from loan_manager.infrastructure.repositories.sqlalchemy_turn_feedback_store import (
    SqlAlchemyTurnFeedbackStore,
)
from loan_manager.infrastructure.repositories.sqlalchemy_turn_recorder import (
    SqlAlchemyTurnRecorder,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

NOTE = "zorbaxquill owes 7654321 and was left out"
QUESTION = "what does wendelmarsh owe?"
ANSWER = "wendelmarsh owes 7654321 on 2026_05_001"
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


def _principal(user_id: str) -> Principal:
    return Principal(user_id=user_id, email="", org_id="o", org_name="O", role=Role.VIEWER)


def _record(turn_id: str, asked_by: str | None, *, outcome=TurnOutcome.ANSWERED) -> TurnRecord:
    final = TraceEvent(TraceKind.FINAL, 1, 6, text=ANSWER, outcome=outcome)
    return TurnRecord(
        conversation_id="c1", turn_id=turn_id, prompt_version="pv-7", user_text=QUESTION,
        outcome=outcome, step_count=1, events=(final,), completions=(), latency_ms=5,
        asked_by=asked_by,
    )


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture()
def clock():
    state = {"now": T0}
    return state


@pytest.fixture()
def recorder(factory, clock):
    return SqlAlchemyTurnRecorder(factory, now=lambda: clock["now"])


@pytest.fixture()
def store(factory):
    return SqlAlchemyTurnFeedbackStore(factory)


def _row(factory, turn_id: str) -> AgentTurnModel:
    with factory() as s:
        return s.get(AgentTurnModel, turn_id)


# ---- the recorder keeps who asked, encrypted -------------------------------------------


def test_the_recorder_keeps_who_asked_inside_the_encrypted_trace(recorder, factory, engine) -> None:
    recorder.record(_record("t1", "user-1"))

    assert _row(factory, "t1").react_trace["asked_by"] == "user-1"
    with engine.connect() as conn:
        raw = conn.exec_driver_sql("SELECT react_trace_ct FROM agent_turns").scalar_one()
    assert b"user-1" not in raw and b"asked_by" not in raw


# ---- rating ----------------------------------------------------------------------------


def test_the_asker_rates_their_turn_down_with_a_note(recorder, store, factory) -> None:
    recorder.record(_record("t1", "user-1"))

    assert store.rate("t1", "user-1", Rating.DOWN, NOTE) is True

    row = _row(factory, "t1")
    assert (row.feedback, row.feedback_note) == ("down", NOTE)


def test_the_note_is_ciphertext_in_the_ledger_file(recorder, store, engine) -> None:
    recorder.record(_record("t1", "user-1"))
    store.rate("t1", "user-1", Rating.DOWN, NOTE)

    with engine.connect() as conn:
        raw = conn.exec_driver_sql("SELECT feedback, feedback_note_ct FROM agent_turns").one()
    assert raw[0] == "down"
    assert isinstance(raw[1], bytes)
    for needle in (b"zorbaxquill", b"7654321", b"left out"):
        assert needle not in raw[1]


def test_rating_again_changes_the_rating_and_a_thumbs_up_clears_the_note(
    recorder, store, factory
) -> None:
    recorder.record(_record("t1", "user-1"))
    store.rate("t1", "user-1", Rating.DOWN, NOTE)

    store.rate("t1", "user-1", Rating.UP, None)

    row = _row(factory, "t1")
    assert (row.feedback, row.feedback_note) == ("up", None)


def test_a_thumbs_up_never_stores_a_note_even_if_one_is_passed(recorder, store, factory) -> None:
    recorder.record(_record("t1", "user-1"))

    store.rate("t1", "user-1", Rating.UP, NOTE)

    assert _row(factory, "t1").feedback_note is None


def test_a_second_thumbs_down_replaces_the_note(recorder, store, factory) -> None:
    recorder.record(_record("t1", "user-1"))
    store.rate("t1", "user-1", Rating.DOWN, None)
    store.rate("t1", "user-1", Rating.DOWN, NOTE)

    assert _row(factory, "t1").feedback_note == NOTE


def test_another_users_turn_is_refused_and_left_untouched(recorder, store, factory) -> None:
    recorder.record(_record("t1", "user-1"))

    assert store.rate("t1", "user-2", Rating.DOWN, NOTE) is False

    row = _row(factory, "t1")
    assert (row.feedback, row.feedback_note) == (None, None)


def test_a_turn_that_does_not_exist_is_refused_the_same_way(store) -> None:
    assert store.rate("nope", "user-1", Rating.UP, None) is False


@pytest.mark.parametrize("asker", [None, ""])
def test_a_turn_with_no_recorded_asker_cannot_be_rated_by_anyone(
    recorder, store, factory, asker
) -> None:
    recorder.record(_record("t1", asker))

    assert store.rate("t1", "user-1", Rating.UP, None) is False
    assert store.rate("t1", "", Rating.UP, None) is False
    assert _row(factory, "t1").feedback is None


def test_a_turn_recorded_before_asked_by_existed_cannot_be_rated(store, factory) -> None:
    with factory() as s:
        s.add(
            AgentTurnModel(
                id="old", conversation_id="c", user_message="q", react_trace={"events": []},
                latency_ms=1, key_version=1, created_at=datetime(2026, 11, 1),
                prompt_version="pv", outcome="answered", step_count=1,
            )
        )
        s.commit()

    assert store.rate("old", "user-1", Rating.UP, None) is False


# ---- through the use case, and the Health counts ---------------------------------------


def test_the_use_case_rates_the_callers_turn_and_refuses_anothers(recorder, store, factory) -> None:
    recorder.record(_record("t1", "user-1"))
    use_case = RecordAnswerFeedback(store)

    use_case.execute("t1", "down", NOTE, _principal("user-1"))
    with pytest.raises(TurnNotFoundError):
        use_case.execute("t1", "up", None, _principal("user-2"))

    assert _row(factory, "t1").feedback == "down"


def test_the_health_feedback_counts_move_when_a_turn_is_rated(recorder, store, factory) -> None:
    metrics = SqlAlchemyMetricsStore(factory)
    since = T0 - timedelta(days=1)
    for n in range(3):
        recorder.record(_record(f"t{n}", "user-1"))
    before = metrics.feedback_counts(since)

    store.rate("t0", "user-1", Rating.UP, None)
    store.rate("t1", "user-1", Rating.DOWN, NOTE)
    store.rate("t2", "user-1", Rating.DOWN, None)
    store.rate("t2", "user-1", Rating.UP, None)  # changed its mind: counted once, as up

    after = metrics.feedback_counts(since)
    assert (before.up, before.down) == (0, 0)
    assert (after.up, after.down) == (2, 1)


# ---- the month read --------------------------------------------------------------------


def test_rated_between_returns_rated_turns_of_the_range_with_their_text(
    recorder, store, clock
) -> None:
    clock["now"] = T0
    recorder.record(_record("in-down", "user-1"))
    clock["now"] = T0 + timedelta(days=1)
    recorder.record(_record("in-up", "user-1"))
    clock["now"] = T0 + timedelta(days=2)
    recorder.record(_record("unrated", "user-1"))
    clock["now"] = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)  # first instant
    recorder.record(_record("first-instant", "user-1"))
    store.rate("first-instant", "user-1", Rating.UP, None)
    clock["now"] = datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc)
    recorder.record(_record("too-early", "user-1"))
    clock["now"] = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
    recorder.record(_record("too-late", "user-1"))
    store.rate("in-down", "user-1", Rating.DOWN, NOTE)
    store.rate("in-up", "user-1", Rating.UP, None)
    store.rate("too-early", "user-1", Rating.UP, None)
    store.rate("too-late", "user-1", Rating.UP, None)

    items = store.rated_between(datetime(2026, 12, 1), datetime(2027, 1, 1))

    assert [i.turn_id for i in items] == ["first-instant", "in-down", "in-up"]
    down = items[1]
    assert (down.rating, down.note, down.question, down.answer) == (
        Rating.DOWN, NOTE, QUESTION, ANSWER,
    )
    assert (down.prompt_version, down.outcome, down.model) == ("pv-7", "answered", None)
