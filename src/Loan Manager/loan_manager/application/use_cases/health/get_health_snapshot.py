from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from loan_manager.application.health_metrics import WINDOW, HealthSnapshot, compute_health
from loan_manager.application.interfaces.metrics import MetricsReader


class GetHealthSnapshot:
    """What the Health view shows: use-case and agent latency, cost against the
    cap, approvals. `month_to_date` and `cap` are callables so the view reads
    them fresh on every refresh."""

    def __init__(
        self,
        reader: MetricsReader,
        month_to_date: Callable[[], Decimal],
        cap: Callable[[], Decimal],
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        window: timedelta = WINDOW,
    ) -> None:
        self._reader = reader
        self._month_to_date = month_to_date
        self._cap = cap
        self._now = now
        self._window = window

    def execute(self) -> HealthSnapshot:
        since = self._now().replace(tzinfo=None) - self._window
        decisions, untracked = self._reader.proposal_decisions()
        return compute_health(
            self._reader.events_since(since),
            since,
            month_to_date=self._month_to_date(),
            cap=self._cap(),
            decisions=decisions,
            approved_untracked=untracked,
            feedback=self._reader.feedback_counts(since),
        )
