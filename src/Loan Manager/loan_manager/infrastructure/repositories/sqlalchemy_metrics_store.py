"""Local metrics store (ARB D-19 items 19-20, lane I): writes and reads
`metrics_events`, folds old events into `metrics_daily`, and reads the approval
decisions (`reports`) and thumbs (`agent_turns.feedback`) the Health view needs.

NPI: this store holds names of use cases and models, durations, outcome and
exception type names, and counts, never a borrower name, group, amount or text.
The only encrypted-table reads are plaintext columns (`reports.actor`,
`status`, `owner_edited`; `agent_turns.feedback`).

Writes never raise (the `MetricsSink` contract): a failure is counted in
`failure_count` and logged as the exception CLASS NAME only. Each call uses its
own short session, so an agent worker thread and the UI thread do not share one.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from loan_manager.application.agent.metrics import (
    ProposalDecision,
    ProposalStatus,
    turn_cost,
)
from loan_manager.application.interfaces.metrics import (
    KIND_AGENT_TURN,
    KIND_CAP_HIT,
    KIND_MODEL_CALL,
    KIND_TOOL_CALL,
    KIND_USE_CASE,
    OUTCOME_FALLBACK,
    OUTCOME_OK,
    OUTCOME_REFUSED,
    FeedbackCounts,
    MetricEvent,
)
from loan_manager.application.interfaces.turn_recorder import TurnRecord
from loan_manager.domain.value_objects.status import ReportStatus
from loan_manager.infrastructure.database.models import (
    AgentDecisionTallyModel,
    AgentTurnModel,
    MetricsDailyModel,
    MetricsEventModel,
    ReportModel,
)

logger = logging.getLogger(__name__)

RAW_RETENTION_DAYS = 90
_NAME_MAX = 80


def _cost_text(cost: Decimal | None) -> str | None:
    return None if cost is None else format(cost, "f")


def _clip(text: str) -> str:
    return text[:_NAME_MAX]


class SqlAlchemyMetricsStore:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        background: bool = False,
        queue_size: int = 1000,
    ) -> None:
        self._session_factory = session_factory
        self._now = now
        self.failure_count = 0
        self.dropped_count = 0
        # With `background`, writes are queued and one daemon thread inserts
        # them, so a locked ledger can never stall the caller (the UI thread).
        # A full queue drops the event and counts it.
        self._queue: queue.Queue | None = None
        self._writer: threading.Thread | None = None
        self._closed = False
        self._lock = threading.Lock()  # makes `_closed` and the queue put one step
        if background:
            self._queue = queue.Queue(maxsize=queue_size)
            self._writer = threading.Thread(target=self._drain, name="metrics-writer", daemon=True)
            self._writer.start()

    def _drain(self) -> None:
        assert self._queue is not None
        while True:
            events = self._queue.get()
            try:
                if events is None:  # close(): the sentinel that ends the writer
                    return
                self._write(events)
            finally:
                self._queue.task_done()

    def close(self, timeout: float = 5.0) -> bool:
        """Write what is queued, then stop the writer thread and wait for it. Later events are
        dropped and counted. Safe to call twice.

        Returns True when no writer is left running (also for a store with no writer). Returns
        False when the writer did not finish within `timeout` (a write stuck behind a held
        lock): the caller MUST then leave the engine alone, because that thread may still be
        committing on it. Disposing an engine under a live writer crashed the interpreter in
        SQLite's C code (PR 109), so every shutdown closes the store first, and disposes only
        if this returned True."""
        if self._queue is None or self._writer is None:
            return True
        with self._lock:
            first = not self._closed
            self._closed = True  # from here `_add` drops, so nothing is queued after the sentinel
        if first:
            try:
                self._queue.put(None, timeout=timeout)
            except queue.Full:
                return False
        self._writer.join(timeout)
        return not self._writer.is_alive()

    def flush(self) -> None:
        """Wait until every queued write has been attempted (tests, shutdown)."""
        if self._queue is not None:
            self._queue.join()

    # -- writes (never raise) ----------------------------------------------

    def record_use_case(
        self, name: str, duration_ms: int, outcome: str, error_type: str | None = None
    ) -> None:
        self._add(
            [MetricEvent(self._naive_now(), KIND_USE_CASE, name, duration_ms, outcome, error_type)]
        )

    def record_cap_hit(self, name: str) -> None:
        """One event per refused call: the cap's name and a count of one. Nothing else."""
        self._add([MetricEvent(self._naive_now(), KIND_CAP_HIT, _clip(name), 0, OUTCOME_REFUSED)])

    def record_agent_turn(self, record: TurnRecord) -> None:
        try:
            at = self._naive_now()
            cost, unpriced = turn_cost(record)
            all_unpriced = bool(record.completions) and unpriced == len(record.completions)
            prompt = sum(c.usage.prompt_tokens or 0 for c in record.completions)
            completion = sum(c.usage.completion_tokens or 0 for c in record.completions)
            events = [
                MetricEvent(
                    at,
                    KIND_AGENT_TURN,
                    "agent_turn",
                    int(record.latency_ms or 0),
                    record.outcome.value,
                    None,
                    record.step_count,
                    prompt,
                    completion,
                    len(record.completions),
                    None if all_unpriced else cost,
                    unpriced,
                )
            ]
            fell_back = record.fell_back if len(record.fell_back) == len(record.completions) else ()
            events += [
                MetricEvent(
                    at,
                    KIND_MODEL_CALL,
                    _clip(c.model or "unknown"),
                    round(c.usage.latency_ms),
                    OUTCOME_FALLBACK if fell_back and fell_back[i] else OUTCOME_OK,
                )
                for i, c in enumerate(record.completions)
            ]
            events += [
                MetricEvent(
                    at,
                    KIND_TOOL_CALL,
                    _clip(timing.tool),
                    round(timing.latency_ms),
                    OUTCOME_OK,
                )
                for timing in record.tool_timings
            ]
        except Exception as exc:  # noqa: BLE001
            self.failure_count += 1
            logger.warning("agent turn metrics not built: %s", type(exc).__name__)
            return
        self._add(events)

    def _naive_now(self) -> datetime:
        return self._now().replace(tzinfo=None)

    def _add(self, events: Sequence[MetricEvent]) -> None:
        if self._queue is None:
            self._write(events)
            return
        with self._lock:
            if self._closed:
                self.dropped_count += 1
                return
            try:
                self._queue.put_nowait(list(events))
            except queue.Full:
                self.dropped_count += 1

    def _write(self, events: Sequence[MetricEvent]) -> None:
        session: Session | None = None
        try:
            session = self._session_factory()
            session.add_all(
                MetricsEventModel(
                    at=e.at,
                    kind=e.kind,
                    name=_clip(e.name),
                    duration_ms=max(e.duration_ms, 0),
                    outcome=e.outcome,
                    error_type=e.error_type and _clip(e.error_type),
                    steps=e.steps,
                    prompt_tokens=e.prompt_tokens,
                    completion_tokens=e.completion_tokens,
                    model_calls=e.model_calls,
                    cost_usd=_cost_text(e.cost_usd),
                    unpriced_calls=e.unpriced_calls,
                )
                for e in events
            )
            session.commit()
        except Exception as exc:  # noqa: BLE001 - the contract: never raise
            if session is not None:
                with contextlib.suppress(Exception):
                    session.rollback()
            self.failure_count += 1
            logger.warning("metrics not recorded: %s", type(exc).__name__)
        finally:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()

    # -- retention -----------------------------------------------------------

    def prune(self, keep_days: int = RAW_RETENTION_DAYS) -> int:
        """Fold raw events older than `keep_days` (whole days) into
        `metrics_daily` and delete them, in one transaction. Returns how many raw
        rows were folded. Never raises; 0 on failure."""
        session: Session | None = None
        try:
            cutoff = datetime.combine(
                (self._naive_now() - timedelta(days=keep_days)).date(), time.min
            )
            session = self._session_factory()
            # Delete first and fold only what this call really deleted, so two
            # prunes at once cannot fold the same rows twice.
            old = session.execute(
                delete(MetricsEventModel)
                .where(MetricsEventModel.at < cutoff)
                .returning(
                    MetricsEventModel.at,
                    MetricsEventModel.kind,
                    MetricsEventModel.name,
                    MetricsEventModel.outcome,
                    MetricsEventModel.duration_ms,
                    MetricsEventModel.steps,
                    MetricsEventModel.prompt_tokens,
                    MetricsEventModel.completion_tokens,
                    MetricsEventModel.cost_usd,
                )
            ).all()
            if not old:
                session.rollback()
                return 0
            groups: dict[tuple[date, str, str, str], list] = defaultdict(list)
            for row in old:
                groups[(row.at.date(), row.kind, row.name, row.outcome)].append(row)
            for key, rows in groups.items():
                total_cost = Decimal(0)
                for r in rows:
                    with contextlib.suppress(InvalidOperation, TypeError):
                        total_cost += Decimal(r.cost_usd or 0)
                daily = session.get(MetricsDailyModel, key)
                if daily is None:
                    daily = MetricsDailyModel(
                        day=key[0],
                        kind=key[1],
                        name=key[2],
                        outcome=key[3],
                        calls=0,
                        total_ms=0,
                        max_ms=0,
                        steps=0,
                        prompt_tokens=0,
                        completion_tokens=0,
                        cost_usd="0",
                    )
                    session.add(daily)
                daily.calls += len(rows)
                daily.total_ms += sum(r.duration_ms for r in rows)
                daily.max_ms = max(daily.max_ms, max(r.duration_ms for r in rows))
                daily.steps += sum(r.steps or 0 for r in rows)
                daily.prompt_tokens += sum(r.prompt_tokens or 0 for r in rows)
                daily.completion_tokens += sum(r.completion_tokens or 0 for r in rows)
                daily.cost_usd = format(Decimal(daily.cost_usd) + total_cost, "f")
            session.commit()
            return len(old)
        except Exception as exc:  # noqa: BLE001
            if session is not None:
                with contextlib.suppress(Exception):
                    session.rollback()
            self.failure_count += 1
            logger.warning("metrics retention failed: %s", type(exc).__name__)
            return 0
        finally:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()

    # -- reads ---------------------------------------------------------------

    def events_since(self, since: datetime) -> list[MetricEvent]:
        session = self._session_factory()
        try:
            rows = session.execute(
                select(MetricsEventModel)
                .where(MetricsEventModel.at >= since)
                .order_by(MetricsEventModel.at)
            ).scalars()
            events = []
            for r in rows:
                cost = None
                if r.cost_usd is not None:
                    with contextlib.suppress(InvalidOperation):
                        cost = Decimal(r.cost_usd)
                events.append(
                    MetricEvent(
                        r.at,
                        r.kind,
                        r.name,
                        r.duration_ms,
                        r.outcome,
                        r.error_type,
                        r.steps,
                        r.prompt_tokens,
                        r.completion_tokens,
                        r.model_calls,
                        cost,
                        r.unpriced_calls,
                    )
                )
            return events
        finally:
            with contextlib.suppress(Exception):
                session.close()

    def proposal_decisions(self) -> tuple[list[ProposalDecision], int]:
        session = self._session_factory()
        try:
            rows = session.execute(
                select(ReportModel.status, ReportModel.owner_edited).where(
                    ReportModel.actor == "AGENT",
                    ReportModel.status.in_(
                        [
                            s.value
                            for s in (
                                ReportStatus.APPROVED,
                                ReportStatus.REVERTED,
                                ReportStatus.DECLINED,
                            )
                        ]
                    ),
                )
            ).all()
            # Decided AGENT reports deleted since (expiry purge, owner's Delete): counted when they
            # went, so the rate stays all-time (lane DEL fix cycle, N2).
            gone = dict(
                session.execute(
                    select(AgentDecisionTallyModel.outcome, AgentDecisionTallyModel.reports)
                ).all()
            )
        finally:
            with contextlib.suppress(Exception):
                session.close()
        decisions: list[ProposalDecision] = (
            [ProposalDecision(ProposalStatus.APPROVED, False)] * gone.get("approved", 0)
            + [ProposalDecision(ProposalStatus.APPROVED, True)] * gone.get("approved_edited", 0)
            + [ProposalDecision(ProposalStatus.REJECTED)] * gone.get("rejected", 0)
        )
        untracked = gone.get("untracked", 0)
        for status, edited in rows:
            if edited is None:
                untracked += (
                    1  # decided before edit tracking existed: left out, whatever the decision
                )
            elif status == ReportStatus.DECLINED.value:
                decisions.append(ProposalDecision(ProposalStatus.REJECTED))
            else:
                decisions.append(ProposalDecision(ProposalStatus.APPROVED, bool(edited)))
        return decisions, untracked

    def feedback_counts(self, since: datetime) -> FeedbackCounts:
        session = self._session_factory()
        try:
            counts = dict(
                session.execute(
                    select(AgentTurnModel.feedback, func.count())
                    .where(AgentTurnModel.created_at >= since, AgentTurnModel.feedback.is_not(None))
                    .group_by(AgentTurnModel.feedback)
                ).all()
            )
            return FeedbackCounts(counts.get("up", 0), counts.get("down", 0))
        finally:
            with contextlib.suppress(Exception):
                session.close()
