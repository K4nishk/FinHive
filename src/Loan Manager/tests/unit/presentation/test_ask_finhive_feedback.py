"""Wave 3, lane W-F (Q40): the thumbs under an Ask FinHive answer (offscreen, recorded fakes)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.application.interfaces.turn_feedback import Rating
from loan_manager.application.use_cases.agent.record_answer_feedback import (
    RecordAnswerFeedback,
)
from loan_manager.application.use_cases.agent.run_agent_turn import TurnResult
from loan_manager.infrastructure.database.models import AgentTurnModel, Base
from loan_manager.infrastructure.repositories.sqlalchemy_turn_feedback_store import (
    SqlAlchemyTurnFeedbackStore,
)
from loan_manager.infrastructure.repositories.sqlalchemy_turn_recorder import (
    SqlAlchemyTurnRecorder,
)
from loan_manager.presentation.tabs.ask_finhive_tab import (
    FEEDBACK_FAILED_TEXT,
    FEEDBACK_NOTE_SAVED_TEXT,
    FEEDBACK_SAVED_TEXT,
    AskFinHiveTab,
)
from loan_manager.presentation.themes.theme_manager import ThemeManager
from loan_manager.presentation.workers.agent_worker import LOCAL_OWNER, WorkerResult
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from .conftest import (
    OVERDUE_QUESTION,
    FakeRunTurn,
    StubContainer,
    cassette_llm,
    failing_turn,
)

NOTE = "zorbaxquill is missing, 7654321 too"


class Spy:
    """Stands in for `RecordAnswerFeedback`: records its calls, can be told to fail."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self.error = error

    def execute(self, turn_id, rating, note, principal) -> None:
        self.calls.append((turn_id, rating, note, principal))
        if self.error is not None:
            raise self.error


class RatingContainer(StubContainer):
    def __init__(self, spy: Spy, **kwargs) -> None:
        super().__init__(**kwargs)
        self.spy = spy

    def get_record_answer_feedback(self):
        return self.spy


def _answered_turn(turn_id: str = "turn-7") -> FakeRunTurn:
    return FakeRunTurn(result=TurnResult(TurnOutcome.ANSWERED, "two loans are overdue", turn_id, 1))


def _tab(container) -> AskFinHiveTab:
    tab = AskFinHiveTab(container, ThemeManager)
    tab.resize(1100, 700)
    tab.show()
    return tab


def _ask(tab, wait_until) -> None:
    tab._input.setText(OVERDUE_QUESTION)
    tab._ask_btn.click()
    wait_until(lambda: not tab._busy and tab._worker is None)


@pytest.fixture()
def rated(qapp, wait_until):
    spy = Spy()
    tab = _tab(RatingContainer(spy, run_turn=_answered_turn()))
    _ask(tab, wait_until)
    return tab, spy


def test_the_thumbs_are_hidden_before_any_answer(qapp) -> None:
    tab = _tab(StubContainer(run_turn=_answered_turn()))

    assert not tab._feedback.isVisible()


def test_the_thumbs_show_under_an_answered_turn_and_the_note_box_does_not(rated) -> None:
    tab, _ = rated

    assert tab._feedback.isVisible()
    assert tab._up_btn.isVisible() and tab._down_btn.isVisible()
    assert not tab._feedback_note.isVisible() and not tab._send_note_btn.isVisible()
    assert (tab._up_btn.text(), tab._down_btn.text()) == ("\U0001F44D", "\U0001F44E")


@pytest.mark.parametrize(
    "outcome",
    [TurnOutcome.BUDGET_EXHAUSTED, TurnOutcome.LLM_ERROR, TurnOutcome.INTERNAL_ERROR,
     TurnOutcome.INCOMPLETE_ANSWER, TurnOutcome.SPEND_CAP_REACHED],
)
def test_the_thumbs_never_show_on_a_turn_that_was_not_answered(qapp, wait_until, outcome) -> None:
    tab = _tab(RatingContainer(Spy(), run_turn=failing_turn(outcome)))

    _ask(tab, wait_until)

    assert not tab._feedback.isVisible()


def test_an_answer_with_no_turn_id_cannot_be_rated(qapp) -> None:
    tab = _tab(StubContainer(run_turn=_answered_turn()))

    tab._on_done(WorkerResult(TurnOutcome.ANSWERED, "an answer", None, None))

    assert not tab._feedback.isVisible()


def test_the_thumbs_do_not_show_when_ask_finhive_is_not_set_up(qapp) -> None:
    tab = _tab(StubContainer(run_turn=_answered_turn()))

    tab._on_done(
        WorkerResult(TurnOutcome.ANSWERED, "x", None, None, not_configured=True, turn_id="t")
    )

    assert not tab._feedback.isVisible()


def test_a_thumbs_up_saves_up_with_no_note_for_this_turn_as_the_local_owner(rated) -> None:
    tab, spy = rated

    tab._up_btn.click()

    assert spy.calls == [("turn-7", Rating.UP, None, LOCAL_OWNER)]
    assert tab._up_btn.isChecked() and not tab._down_btn.isChecked()
    assert tab._feedback_status.text() == FEEDBACK_SAVED_TEXT
    assert not tab._feedback_note.isVisible()


def test_a_thumbs_down_saves_down_at_once_and_opens_the_optional_box(rated) -> None:
    tab, spy = rated

    tab._down_btn.click()

    assert spy.calls == [("turn-7", Rating.DOWN, None, LOCAL_OWNER)]
    assert tab._down_btn.isChecked() and not tab._up_btn.isChecked()
    assert tab._feedback_note.isVisible() and tab._send_note_btn.isVisible()
    assert tab._feedback_note.placeholderText().startswith("What's missing?")


def test_sending_the_note_saves_it_with_the_thumbs_down(rated) -> None:
    tab, spy = rated
    tab._down_btn.click()

    tab._feedback_note.setPlainText(f"  {NOTE}  ")
    tab._send_note_btn.click()

    assert spy.calls[-1] == ("turn-7", Rating.DOWN, NOTE, LOCAL_OWNER)
    assert tab._feedback_status.text() == FEEDBACK_NOTE_SAVED_TEXT


def test_sending_an_empty_note_writes_nothing_more(rated) -> None:
    tab, spy = rated
    tab._down_btn.click()

    tab._send_note_btn.click()

    assert len(spy.calls) == 1


def test_a_second_click_on_the_other_thumb_changes_the_rating_and_closes_the_box(rated) -> None:
    tab, spy = rated
    tab._down_btn.click()
    tab._feedback_note.setPlainText(NOTE)

    tab._up_btn.click()

    assert [c[1] for c in spy.calls] == [Rating.DOWN, Rating.UP]
    assert spy.calls[-1][2] is None
    assert tab._up_btn.isChecked() and not tab._down_btn.isChecked()
    assert not tab._feedback_note.isVisible()
    assert tab._feedback_note.toPlainText() == ""  # the unsent reason does not outlive the opinion


def test_clicking_the_chosen_thumb_again_writes_nothing_and_keeps_it_chosen(rated) -> None:
    tab, spy = rated
    tab._up_btn.click()

    tab._up_btn.click()

    assert len(spy.calls) == 1
    assert tab._up_btn.isChecked()


def test_the_note_box_stops_at_1000_characters(rated) -> None:
    tab, spy = rated
    tab._down_btn.click()

    tab._feedback_note.setPlainText("a" * 1500)

    assert len(tab._feedback_note.toPlainText()) == 1000
    tab._send_note_btn.click()
    assert len(spy.calls[-1][2]) == 1000


def test_a_failed_save_shows_fixed_text_keeps_the_old_rating_and_logs_the_type_only(
    qapp, wait_until, caplog
) -> None:
    spy = Spy(error=RuntimeError(NOTE))
    tab = _tab(RatingContainer(spy, run_turn=_answered_turn()))
    _ask(tab, wait_until)

    with caplog.at_level(logging.DEBUG):
        tab._down_btn.click()

    assert tab._feedback_status.text() == FEEDBACK_FAILED_TEXT
    assert not tab._down_btn.isChecked() and not tab._feedback_note.isVisible()
    assert "RuntimeError" in caplog.text
    assert "zorbaxquill" not in caplog.text and "7654321" not in caplog.text


def test_a_note_is_not_logged_when_it_is_saved(rated, caplog) -> None:
    tab, _ = rated
    tab._down_btn.click()
    tab._feedback_note.setPlainText(NOTE)

    with caplog.at_level(logging.DEBUG):
        tab._send_note_btn.click()

    assert "zorbaxquill" not in caplog.text


def test_a_new_question_hides_the_thumbs_and_forgets_the_last_turn(rated, wait_until) -> None:
    tab, spy = rated
    tab._down_btn.click()
    tab._feedback_note.setPlainText(NOTE)

    tab._input.setText("another question")
    tab._ask_btn.click()
    wait_until(lambda: not tab._busy and tab._worker is None)

    assert tab._rating is None and tab._feedback_note.toPlainText() == ""
    assert not tab._up_btn.isChecked() and not tab._down_btn.isChecked()
    assert tab._feedback.isVisible()  # the NEW answer can be rated, from a clean state
    assert tab._feedback_status.text() == ""


def test_a_new_conversation_hides_the_thumbs(rated) -> None:
    tab, _ = rated

    tab._new_btn.click()

    assert not tab._feedback.isVisible() and tab._turn_id is None


def test_the_buttons_have_names_a_screen_reader_can_read(rated) -> None:
    tab, _ = rated

    assert tab._up_btn.accessibleName() and tab._down_btn.accessibleName()
    assert tab._feedback_note.accessibleName()
    assert tab._up_btn.accessibleName() != tab._down_btn.accessibleName()


def test_a_real_turn_is_rated_end_to_end_and_the_health_thumbs_count_moves(
    qapp, wait_until
) -> None:
    """The real graph, recorder, store and use case: the turn the tab ran is the turn the
    thumbs lands on, because the recorder stored the desktop's own user id as its asker."""
    from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
        SqlAlchemyMetricsStore,
    )

    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    container = RatingContainer(
        SimpleNamespace(execute=lambda *a: RecordAnswerFeedback(
            SqlAlchemyTurnFeedbackStore(factory)
        ).execute(*a)),
        llm=cassette_llm(),
        recorder=SqlAlchemyTurnRecorder(factory),
    )
    tab = _tab(container)
    _ask(tab, wait_until)
    assert tab._feedback.isVisible()
    metrics = SqlAlchemyMetricsStore(factory)
    from datetime import datetime, timedelta, timezone

    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)  # naive UTC
    assert (metrics.feedback_counts(since).up, metrics.feedback_counts(since).down) == (0, 0)

    tab._down_btn.click()
    tab._feedback_note.setPlainText(NOTE)
    tab._send_note_btn.click()

    with factory() as session:
        row = session.query(AgentTurnModel).one()
        assert (row.feedback, row.feedback_note) == ("down", NOTE)
    counts = metrics.feedback_counts(since)
    assert (counts.up, counts.down) == (0, 1)
