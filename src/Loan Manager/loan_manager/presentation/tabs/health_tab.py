"""Health tab (ARB D-19 item 20, lane I): how the app and the agent are doing.

Reads one `HealthSnapshot` from `container.get_health_snapshot()` and shows it.
No numbers are computed here. Every figure comes from local operational
metrics, which hold no names or amounts; with no data each block says so.
"""

from __future__ import annotations

import logging

from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from loan_manager.application.agent.metrics import Availability, Percentiles
from loan_manager.application.health_metrics import HealthSnapshot
from loan_manager.presentation.widgets.health_table_model import (
    UseCaseHealthModel,
    format_ms,
    format_pct,
)

logger = logging.getLogger(__name__)

NO_DATA = "No data yet"


def _latency_text(label: str, p: Percentiles | None) -> str:
    if p is None:
        return f"{label}: {NO_DATA}"
    return (
        f"{label}: p50 {format_ms(p.p50)} ms, p95 {format_ms(p.p95)} ms, "
        f"p99 {format_ms(p.p99)} ms ({p.count} calls)"
    )


class HealthTab(QWidget):
    def __init__(self, container, theme_manager, parent=None) -> None:
        super().__init__(parent)
        self._container = container
        self._theme = theme_manager

        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        self._window_label = QLabel("")
        top.addWidget(self._window_label, 1)
        self._refresh_btn = QPushButton("Refresh")
        self._refresh_btn.setAccessibleName("Refresh health")
        self._refresh_btn.clicked.connect(self.refresh)
        top.addWidget(self._refresh_btn)
        layout.addLayout(top)

        # Use cases
        uc_box = QGroupBox("Use cases")
        uc_layout = QVBoxLayout(uc_box)
        self._uc_model = UseCaseHealthModel(self)
        self._uc_table = QTableView()
        self._uc_table.setModel(self._uc_model)
        self._uc_table.setAccessibleName("Use case latency and failures")
        self._uc_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self._uc_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._uc_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._uc_empty = QLabel(NO_DATA)
        self._uc_note = QLabel(
            "Failure rate is unhandled errors over all calls. Refused calls "
            "(expected answers such as a validation or a not-found) are counted apart."
        )
        self._uc_note.setWordWrap(True)
        uc_layout.addWidget(self._uc_empty)
        uc_layout.addWidget(self._uc_table)
        uc_layout.addWidget(self._uc_note)
        layout.addWidget(uc_box, 1)

        # Agent
        agent_box = QGroupBox("Ask FinHive agent")
        agent_layout = QVBoxLayout(agent_box)
        self._turn_latency = QLabel(NO_DATA)
        self._model_latency = QLabel(NO_DATA)
        self._tool_latency = QLabel("Tool call latency: not recorded yet")
        self._outcomes = QLabel(NO_DATA)
        self._volume = QLabel(NO_DATA)
        self._cost = QLabel(NO_DATA)
        self._cost_warning = QLabel("")
        self._cost_warning.setVisible(False)
        self._feedback = QLabel(NO_DATA)
        for w in (
            self._turn_latency,
            self._model_latency,
            self._tool_latency,
            self._outcomes,
            self._volume,
            self._cost,
            self._cost_warning,
            self._feedback,
        ):
            w.setWordWrap(True)
            agent_layout.addWidget(w)
        layout.addWidget(agent_box)

        # Approvals
        appr_box = QGroupBox("Agent proposals")
        appr_layout = QVBoxLayout(appr_box)
        self._approvals = QLabel(NO_DATA)
        self._approvals.setWordWrap(True)
        appr_layout.addWidget(self._approvals)
        layout.addWidget(appr_box)

        self.refresh()

    # -- data --------------------------------------------------------------

    def refresh(self) -> None:
        try:
            snapshot = self._container.get_health_snapshot().execute()
        except Exception as exc:  # noqa: BLE001 - a Health fault must not break the app
            logger.warning("health snapshot failed: %s", type(exc).__name__)
            self._window_label.setText("Health could not be read. See the log.")
            return
        self.show_snapshot(snapshot)

    def show_snapshot(self, s: HealthSnapshot) -> None:
        self._window_label.setText(f"Last 7 days, since {s.since:%Y-%m-%d %H:%M} UTC")

        self._uc_model.load(s.use_cases)
        has_rows = bool(s.use_cases)
        self._uc_empty.setVisible(not has_rows)
        self._uc_table.setVisible(has_rows)

        a = s.agent
        self._turn_latency.setText(_latency_text("Turn latency", a.turn_latency))
        self._model_latency.setText(_latency_text("Model call latency", a.model_call_latency))
        if a.turns:
            mix = ", ".join(f"{k} {format_pct(v)}" for k, v in a.outcomes.items())
            self._outcomes.setText(f"Outcomes: {mix}")
            steps = "-" if a.mean_steps is None else f"{float(a.mean_steps):.1f}"
            self._volume.setText(
                f"{a.turns} turns, {steps} steps per turn, {a.prompt_tokens:,} prompt and "
                f"{a.completion_tokens:,} completion tokens. Fallback rate: not recorded yet."
            )
        else:
            self._outcomes.setText(f"Outcomes: {NO_DATA}")
            self._volume.setText(f"Turns: {NO_DATA}")

        c = s.cost
        pct = "" if c.fraction is None else f" ({float(c.fraction) * 100:.0f}% of the cap)"
        self._cost.setText(f"Cost this month: ${c.month_to_date:.4f} of ${c.cap:.2f}{pct}")
        if c.warning:
            self._cost_warning.setText("Cost warning: 80% of the monthly cap is used.")
            colour = self._theme.get_badge_colour("CONFLICT")
            self._cost_warning.setStyleSheet(
                f"background-color: {colour['background']}; color: {colour['text']};"
                " font-weight: bold; padding: 2px 6px;"
            )
        else:
            self._cost_warning.setText("")
            self._cost_warning.setStyleSheet("")
        self._cost_warning.setVisible(c.warning)

        f = s.feedback
        if f.up + f.down:
            self._feedback.setText(
                f"Thumbs up: {format_pct(s.thumbs_up_rate)} ({f.up} up, {f.down} down)"
            )
        else:
            self._feedback.setText(f"Thumbs up: {NO_DATA}")

        ap = s.approvals
        if ap.edit_tracking is Availability.AVAILABLE:
            text = (
                f"Approved with no owner edit: {format_pct(ap.approved_unedited_share)} "
                f"({ap.approved_unedited} of {ap.decided} decided). "
                f"Approved after edit: {ap.approved_after_edit}. Rejected: {ap.rejected}."
            )
        elif ap.decided:
            text = f"Approved: {ap.approved}. Rejected: {ap.rejected}. Edit share: {NO_DATA}."
        else:
            text = f"Decided proposals: {NO_DATA}"
        text += (
            " Reverted proposals count as approved. An edit changed back to the"
            " original value still counts as edited."
        )
        if s.approved_untracked:
            text += f" {s.approved_untracked} decided before edit tracking began are not counted."
        self._approvals.setText(text)
