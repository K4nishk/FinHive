"""Lane I: the Health tab renders from a snapshot, with and without data."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from datetime import datetime  # noqa: E402
from decimal import Decimal  # noqa: E402

from loan_manager.application.agent.metrics import ProposalDecision, ProposalStatus  # noqa: E402
from loan_manager.application.health_metrics import compute_health  # noqa: E402
from loan_manager.application.interfaces.metrics import (  # noqa: E402
    KIND_AGENT_TURN,
    KIND_USE_CASE,
    FeedbackCounts,
    MetricEvent,
)
from loan_manager.presentation.tabs.health_tab import NO_DATA, HealthTab  # noqa: E402
from loan_manager.presentation.themes.theme_manager import ThemeManager  # noqa: E402

NOW = datetime(2026, 12, 2, 10, 0)


class FakeContainer:
    def __init__(self, snapshot=None, fail=False):
        self._snapshot, self._fail = snapshot, fail

    def get_health_snapshot(self):
        outer = self

        class UC:
            def execute(self):
                if outer._fail:
                    raise RuntimeError("Anil Kumar 150000")
                return outer._snapshot

        return UC()


def _snap(events=(), *, mtd="0", decisions=(), untracked=0, feedback=(0, 0)):
    return compute_health(
        list(events),
        NOW,
        month_to_date=Decimal(mtd),
        cap=Decimal("5"),
        decisions=list(decisions),
        approved_untracked=untracked,
        feedback=FeedbackCounts(*feedback),
    )


def _tab(qtbot, snapshot=None, fail=False):
    tab = HealthTab(FakeContainer(snapshot, fail), ThemeManager)
    qtbot.addWidget(tab)
    tab.show()
    return tab


def test_renders_with_no_data(qtbot) -> None:
    tab = _tab(qtbot, _snap())
    assert tab._uc_model.rowCount() == 0
    assert not tab._uc_table.isVisible() and tab._uc_empty.isVisible()
    assert NO_DATA in tab._turn_latency.text() and NO_DATA in tab._approvals.text()
    assert NO_DATA in tab._feedback.text()
    assert "$0.0000 of $5.00" in tab._cost.text()
    assert not tab._cost_warning.isVisible()


def test_shows_use_case_rows_agent_latency_outcomes_and_approvals(qtbot) -> None:
    events = [MetricEvent(NOW, KIND_USE_CASE, "ApproveReport", ms, "ok") for ms in (10, 20, 30)]
    events.append(MetricEvent(NOW, KIND_USE_CASE, "ApproveReport", 5, "error", "RuntimeError"))
    events += [MetricEvent(NOW, KIND_AGENT_TURN, "agent_turn", 200, "answered", steps=2)] * 2
    decisions = [
        ProposalDecision(ProposalStatus.APPROVED, False),
        ProposalDecision(ProposalStatus.APPROVED, True),
        ProposalDecision(ProposalStatus.REJECTED),
    ]
    tab = _tab(qtbot, _snap(events, decisions=decisions, feedback=(3, 1)))
    m = tab._uc_model
    assert m.rowCount() == 1
    row = [m.index(0, c).data() for c in range(m.columnCount())]
    assert row[:2] == ["ApproveReport", "4"] and row[-1] == "25.0%"
    assert "p50 200 ms" in tab._turn_latency.text()
    assert "answered 100.0%" in tab._outcomes.text()
    assert "Approved with no owner edit: 33.3%" in tab._approvals.text()
    assert (
        "Approved after edit: 1" in tab._approvals.text() and "Rejected: 1" in tab._approvals.text()
    )
    assert "75.0%" in tab._feedback.text()


def test_cost_warning_is_shown_at_eighty_percent(qtbot) -> None:
    tab = _tab(qtbot, _snap(mtd="4.00"))
    assert tab._cost_warning.isVisible() and "80%" in tab._cost_warning.text()
    assert "(80% of the cap)" in tab._cost.text()
    tab.show_snapshot(_snap(mtd="1.00"))
    assert not tab._cost_warning.isVisible()


def test_untracked_approvals_are_named_not_counted(qtbot) -> None:
    tab = _tab(qtbot, _snap(decisions=[ProposalDecision(ProposalStatus.REJECTED)], untracked=2))
    assert "2 decided before edit tracking" in tab._approvals.text()
    assert "Edit share: " + NO_DATA in tab._approvals.text()


def test_a_failing_snapshot_does_not_raise_or_leak_the_message(qtbot) -> None:
    tab = _tab(qtbot, fail=True)
    assert "could not be read" in tab._window_label.text()
    assert "Anil" not in tab._window_label.text()


def test_the_view_states_the_two_judgement_calls(qtbot) -> None:
    tab = _tab(qtbot, _snap())
    text = tab._approvals.text()
    assert "Reverted proposals count as approved" in text
    assert "still counts as edited" in text
