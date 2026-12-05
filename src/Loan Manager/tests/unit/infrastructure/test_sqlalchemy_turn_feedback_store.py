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
from loan_manager.infrastructure.database import encrypted_types
from loan_manager.infrastructure.database.models import AgentTurnModel, Base
from loan_manager.infrastructure.database.session import create_sqlite_engine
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


def test_the_asker_id_is_in_no_plaintext_column_but_asked_by(recorder, engine) -> None:
    """N3, amended by Alembic 0009 (wave 4): the id is kept inside the encrypted trace and, as a
    user id (never a name or an email), in `agent_turns.asked_by` for a per-user list. It is in no
    OTHER plaintext column."""
    recorder.record(_record("t1", "user-1"))

    with engine.connect() as conn:
        result = conn.exec_driver_sql("SELECT * FROM agent_turns")
        names, row = list(result.keys()), result.one()
    assert "react_trace_ct" in names
    leaks = [
        name
        for name, value in zip(names, row, strict=True)
        if not name.endswith("_ct")
        and name != "asked_by"
        and "user-1" in (value.decode("latin-1") if isinstance(value, bytes) else str(value))
    ]
    assert leaks == []
    assert row[names.index("asked_by")] == "user-1"  # the one column that holds it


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


def test_a_failed_bind_of_the_note_leaves_the_note_out_of_the_error_text(
    tmp_path, monkeypatch
) -> None:
    """N4: SQLAlchemy puts the bound parameters in a StatementError's text. The note is NPI,
    so the engine the app builds must hide them: the type-only logging rule must not be the
    only guard."""
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    SqlAlchemyTurnRecorder(factory, now=lambda: T0).record(_record("t1", "user-1"))
    real_encrypt = encrypted_types.encrypt_field

    def failing(value, key):
        if "zorbaxquill" in value:
            raise RuntimeError("the cipher failed")
        return real_encrypt(value, key)

    monkeypatch.setattr(encrypted_types, "encrypt_field", failing)

    with pytest.raises(Exception) as caught:  # noqa: PT011 - the wrapper type is the point
        SqlAlchemyTurnFeedbackStore(factory).rate("t1", "user-1", Rating.DOWN, NOTE)

    engine.dispose()
    for needle in ("zorbaxquill", "7654321", "left out"):
        assert needle not in str(caught.value)


# ---- only an answer can be rated (S2) -------------------------------------------------

NOT_ANSWERS = [o for o in TurnOutcome if o is not TurnOutcome.ANSWERED]


@pytest.mark.parametrize("outcome", NOT_ANSWERS, ids=lambda o: o.value)
def test_a_turn_that_did_not_end_as_an_answer_cannot_be_rated(
    recorder, store, factory, outcome
) -> None:
    recorder.record(_record("t1", "user-1", outcome=outcome))

    assert store.rate("t1", "user-1", Rating.DOWN, NOTE) is False

    row = _row(factory, "t1")
    assert (row.feedback, row.feedback_note) == (None, None)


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


# ---- what the review decrypts (S3) -----------------------------------------------------


@pytest.fixture()
def decrypts(monkeypatch):
    """Counts the non-empty values each encrypted column type decrypts."""
    counts = {"text": 0, "json": 0}

    def counting(name, original):
        def wrapper(self, value, dialect):
            if value is not None:
                counts[name] += 1
            return original(self, value, dialect)

        return wrapper

    for name, cls in (("text", encrypted_types.EncryptedString),
                      ("json", encrypted_types.EncryptedJSON)):
        monkeypatch.setattr(cls, "process_result_value", counting(name, cls.process_result_value))
    return counts


def _twenty_rated(recorder, store, engine, factory) -> None:
    for n in range(20):
        recorder.record(_record(f"t{n:02d}", "user-1"))
        store.rate(f"t{n:02d}", "user-1", Rating.DOWN, f"{NOTE} {n}")
    with factory() as session:  # a scored turn: the review must never decrypt the scores
        for row in session.query(AgentTurnModel).all():
            row.eval_scores = {"faithfulness": "1"}
        session.commit()
    with engine.connect() as conn:  # the precondition: these turns do carry eval scores
        scored = conn.exec_driver_sql(
            "SELECT count(*) FROM agent_turns WHERE eval_scores_ct IS NOT NULL"
        ).scalar_one()
    assert scored == 20


def test_rated_by_ids_returns_only_the_asked_turns_with_the_text_a_draft_needs(
    recorder, store, engine, factory
) -> None:
    _twenty_rated(recorder, store, engine, factory)
    recorder.record(_record("unrated", "user-1"))

    items = store.rated_by_ids(["t03", "unrated", "nope"])

    assert [i.turn_id for i in items] == ["t03"]  # unrated and unknown are left out
    assert (items[0].rating, items[0].question, items[0].note) == (
        Rating.DOWN, QUESTION, f"{NOTE} 3",
    )
    assert items[0].created_at == T0.replace(tzinfo=None)


def test_drafting_one_ticked_turn_decrypts_only_that_turns_question_and_note(
    recorder, store, engine, factory, decrypts
) -> None:
    _twenty_rated(recorder, store, engine, factory)
    for key in decrypts:
        decrypts[key] = 0

    store.rated_by_ids(["t03"])

    assert decrypts == {"text": 2, "json": 0}  # the question and the note; no trace, no scores


def test_the_month_read_decrypts_each_trace_once_and_never_the_eval_scores(
    recorder, store, engine, factory, decrypts
) -> None:
    _twenty_rated(recorder, store, engine, factory)
    for key in decrypts:
        decrypts[key] = 0

    items = store.rated_between(datetime(2026, 12, 1), datetime(2027, 1, 1))

    assert len(items) == 20 and items[0].answer == ANSWER
    assert decrypts == {"text": 40, "json": 20}  # question + note, and the trace for the answer


def test_rated_by_ids_reads_a_long_list_in_several_queries_and_misses_none(
    recorder, store, monkeypatch
) -> None:
    from loan_manager.infrastructure.repositories import sqlalchemy_turn_feedback_store as module

    for n in range(7):
        recorder.record(_record(f"t{n}", "user-1"))
        store.rate(f"t{n}", "user-1", Rating.UP, None)
    monkeypatch.setattr(module, "_IDS_PER_QUERY", 3)

    items = store.rated_by_ids([f"t{n}" for n in range(7)] + ["t0", "t0"])  # repeats are fine

    assert sorted(i.turn_id for i in items) == [f"t{n}" for n in range(7)]
