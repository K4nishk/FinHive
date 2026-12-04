"""#74 the Ask FinHive tab: LLM10 (an answer is shown as text), the cloud label,
the monthly-limit notices and the principal the worker passes."""
from __future__ import annotations

from decimal import Decimal

import pytest
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.application.interfaces.identity import Principal, Role
from loan_manager.application.use_cases.agent.run_agent_turn import MAX_STEPS, TurnResult
from loan_manager.presentation.tabs.ask_finhive_tab import (
    CAP_REACHED_TEXT,
    OUTCOME_TEXT,
    AskFinHiveTab,
)
from loan_manager.presentation.themes.theme_manager import ThemeManager
from loan_manager.presentation.workers.agent_worker import LOCAL_OWNER
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from .conftest import FakeRunTurn, StubContainer

HTML_ANSWER = '<b>bold</b> <a href="http://evil.example">click</a> <img src="x">'


def _turn(result: TurnResult) -> FakeRunTurn:
    return FakeRunTurn(
        events=[TraceEvent(TraceKind.FINAL, 1, MAX_STEPS, text=result.text,
                           outcome=result.outcome)],
        result=result,
    )


def _ask(container, wait_until) -> AskFinHiveTab:
    tab = AskFinHiveTab(container, ThemeManager)
    tab.resize(1100, 700)
    tab.show()
    tab._input.setText("how many loans are overdue?")
    tab._ask_btn.click()
    wait_until(lambda: not tab._busy and tab._worker is None)
    return tab


def test_an_answer_holding_html_shows_the_tags_as_text(qapp, wait_until) -> None:
    """LLM10: Qt's default AutoText would render this as HTML."""
    tab = _ask(
        StubContainer(run_turn=_turn(TurnResult(TurnOutcome.ANSWERED, HTML_ANSWER, "t", 1))),
        wait_until,
    )

    assert tab._answer.textFormat() is Qt.TextFormat.PlainText
    assert tab._answer.text() == HTML_ANSWER
    assert not tab._answer.openExternalLinks()


def test_every_label_in_the_tab_is_plain_text(qapp) -> None:
    tab = AskFinHiveTab(StubContainer(run_turn=FakeRunTurn()), ThemeManager)

    labels = tab.findChildren(QLabel)

    assert len(labels) >= 7
    assert {label.textFormat() for label in labels} == {Qt.TextFormat.PlainText}


def test_a_cloud_answer_is_labelled_with_its_model(qapp, wait_until) -> None:
    result = TurnResult(
        TurnOutcome.ANSWERED, "Two.", "t", 1, answered_by="openai/gpt-6-luna", via_cloud=True
    )

    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    assert tab._provenance.text() == "Answered by openai/gpt-6-luna via OpenRouter"
    assert not tab._provenance.isHidden()


def test_a_local_answer_has_no_cloud_label(qapp, wait_until) -> None:
    result = TurnResult(TurnOutcome.ANSWERED, "Two.", "t", 1, answered_by="home", via_cloud=False)

    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    assert tab._provenance.isHidden()


def test_the_label_clears_when_the_next_question_starts(qapp, wait_until) -> None:
    result = TurnResult(TurnOutcome.ANSWERED, "Two.", "t", 1, answered_by="m", via_cloud=True)
    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    tab._clear_views()

    assert tab._provenance.isHidden() and tab._cap_note.isHidden()


@pytest.mark.parametrize("fraction, shown", [("0.79", False), ("0.80", True), ("0.99", True)])
def test_the_tab_warns_from_80_percent_of_the_monthly_limit(
    qapp, wait_until, fraction, shown
) -> None:
    result = TurnResult(TurnOutcome.ANSWERED, "Two.", "t", 1, spend_fraction=Decimal(fraction))

    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    assert (not tab._cap_note.isHidden()) is shown
    if shown:
        assert "monthly limit" in tab._cap_note.text() or "month's limit" in tab._cap_note.text()


def test_at_100_percent_the_tab_says_the_monthly_limit_is_reached(qapp, wait_until) -> None:
    result = TurnResult(
        TurnOutcome.SPEND_CAP_REACHED, "x", "t", 0, spend_fraction=Decimal(1)
    )

    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    assert tab._answer.text() == CAP_REACHED_TEXT == OUTCOME_TEXT[TurnOutcome.SPEND_CAP_REACHED]
    assert "monthly limit" in tab._answer.text()
    assert tab._cap_note.isHidden()  # one message, not two


def test_a_loop_stop_shows_fixed_text(qapp, wait_until) -> None:
    result = TurnResult(TurnOutcome.LOOP_DETECTED, "leaky Anil Kumar", "t", 2)

    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    assert tab._answer.text() == OUTCOME_TEXT[TurnOutcome.LOOP_DETECTED]
    assert "Anil" not in tab._answer.text()


def test_the_desktop_worker_passes_the_local_owner_until_sign_in_exists(qapp, wait_until) -> None:
    run_turn = _turn(TurnResult(TurnOutcome.ANSWERED, "Two.", "t", 1))

    _ask(StubContainer(run_turn=run_turn), wait_until)

    assert run_turn.principals == [LOCAL_OWNER]
    assert isinstance(LOCAL_OWNER, Principal) and LOCAL_OWNER.role is Role.OWNER


def test_the_daily_limit_names_the_cap_and_the_reset_time(qapp, wait_until) -> None:
    result = TurnResult(TurnOutcome.DAILY_CAP_REACHED, "x", "t", 0, daily_call_cap=50)

    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    assert tab._answer.text() == "Daily limit reached (50 calls). It resets at midnight IST."
    assert tab._cap_note.isHidden()  # one message, not two


def test_a_daily_limit_with_no_cap_figure_still_says_when_it_resets(qapp, wait_until) -> None:
    result = TurnResult(TurnOutcome.DAILY_CAP_REACHED, "x", "t", 0)

    tab = _ask(StubContainer(run_turn=_turn(result)), wait_until)

    assert tab._answer.text() == "Daily limit reached. It resets at midnight IST."
