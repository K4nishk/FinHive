"""Month-to-date cloud spend, read from the recorded turns (lane F, #74).

Sums `agent_turns.cost_usd` (a canonical Decimal string) for rows created since
the first of the current month, UTC. A turn whose cost was not reported
(`cost_usd` NULL) adds nothing: the figure is a floor, never an invention.
Reads one column in its own session; it never touches an encrypted column.
"""
from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_manager.infrastructure.database.models import AgentTurnModel

logger = logging.getLogger(__name__)


class SqlAlchemySpendMeter:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._session_factory = session_factory
        self._now = now

    def month_to_date_usd(self) -> Decimal:
        month_start = self._now().replace(
            day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None
        )
        session = self._session_factory()
        try:
            rows = session.execute(
                select(AgentTurnModel.cost_usd).where(
                    AgentTurnModel.created_at >= month_start,
                    AgentTurnModel.cost_usd.is_not(None),
                )
            ).scalars()
            total = Decimal(0)
            for raw in rows:
                try:
                    total += Decimal(raw)
                except (InvalidOperation, TypeError):
                    logger.warning("agent turn cost not numeric")
            return total
        finally:
            with contextlib.suppress(Exception):
                session.close()
