"""Wave 3, lane W-F (Q40): RecordAnswerFeedback rates a turn the caller asked."""

from __future__ import annotations

import pytest
from loan_manager.application.interfaces.identity import Principal, Role
from loan_manager.application.interfaces.turn_feedback import MAX_NOTE_CHARS, Rating
from loan_manager.application.use_cases.agent.record_answer_feedback import (
    InvalidFeedbackError,
    RecordAnswerFeedback,
    TurnNotFoundError,
)

NOTE = "zorbaxquill owes 7654321 and was left out"


def _principal(user_id: str = "user-1", role: Role = Role.VIEWER) -> Principal:
    return Principal(user_id=user_id, email="", org_id="o", org_name="O", role=role)


class FakeStore:
    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.calls: list[tuple] = []

    def rate(self, turn_id, asked_by, rating, note) -> bool:
        self.calls.append((turn_id, asked_by, rating, note))
        return self.result

    def rated_between(self, start, end):  # pragma: no cover - not used here
        return []


def test_a_thumbs_down_with_a_note_reaches_the_store_under_the_callers_user_id() -> None:
    store = FakeStore()

    RecordAnswerFeedback(store).execute("t1", Rating.DOWN, NOTE, _principal("u9"))

    assert store.calls == [("t1", "u9", Rating.DOWN, NOTE)]


@pytest.mark.parametrize("role", list(Role))
def test_every_role_may_rate(role) -> None:
    store = FakeStore()

    RecordAnswerFeedback(store).execute("t1", "up", None, _principal(role=role))

    assert store.calls == [("t1", "user-1", Rating.UP, None)]


def test_the_rating_may_arrive_as_text() -> None:
    store = FakeStore()

    RecordAnswerFeedback(store).execute("t1", "down", None, _principal())

    assert store.calls[0][2] is Rating.DOWN


def test_a_rating_that_is_not_up_or_down_is_refused_and_nothing_is_written() -> None:
    store = FakeStore()

    with pytest.raises(InvalidFeedbackError):
        RecordAnswerFeedback(store).execute("t1", "sideways", None, _principal())

    assert store.calls == []


def test_the_note_is_trimmed_and_a_blank_note_is_no_note() -> None:
    store = FakeStore()
    use_case = RecordAnswerFeedback(store)

    use_case.execute("t1", Rating.DOWN, "  missing the Q2 securities \n", _principal())
    use_case.execute("t2", Rating.DOWN, "   \n ", _principal())

    assert [c[3] for c in store.calls] == ["missing the Q2 securities", None]


def test_a_note_of_exactly_the_limit_is_kept() -> None:
    store = FakeStore()

    RecordAnswerFeedback(store).execute("t1", Rating.DOWN, "x" * MAX_NOTE_CHARS, _principal())

    assert len(store.calls[0][3]) == MAX_NOTE_CHARS == 1000


def test_a_note_one_character_over_the_limit_is_refused_without_echoing_it() -> None:
    store = FakeStore()

    with pytest.raises(InvalidFeedbackError) as refused:
        RecordAnswerFeedback(store).execute(
            "t1", Rating.DOWN, "zorbaxquill" + "x" * MAX_NOTE_CHARS, _principal()
        )

    assert store.calls == []
    assert "zorbaxquill" not in str(refused.value)


def test_a_note_with_a_thumbs_up_is_refused() -> None:
    store = FakeStore()

    with pytest.raises(InvalidFeedbackError) as refused:
        RecordAnswerFeedback(store).execute("t1", Rating.UP, NOTE, _principal())

    assert store.calls == []
    assert "zorbaxquill" not in str(refused.value)


def test_a_turn_the_store_does_not_know_is_not_found_with_a_fixed_sentence() -> None:
    with pytest.raises(TurnNotFoundError) as refused:
        RecordAnswerFeedback(FakeStore(result=False)).execute("t1", Rating.DOWN, NOTE, _principal())

    assert "zorbaxquill" not in str(refused.value) and "t1" not in str(refused.value)
