"""Delete every report whose time is up (wave 4, lane DEL; decisions Q121 to Q123).

One function for every host: the desktop's embedded API runs it at start-up and about once an
hour (`api/lifecycle.py`), and the standalone web service (lane SYNC) calls the same thing. It
imports neither Qt nor FastAPI.

Each report is deleted in its own transaction, under the ledger's write lock, and only if it is
still expired when that transaction reads it again: a report approved, rejected or reverted a
moment earlier has a new clock and stays. A decision that comes a moment later finds no report
and rolls back (`ReportGoneError`). Either it is decided with a new clock, or it is deleted,
never half of each (OWASP A04).

Each deletion writes one log line, `report_expired report=<id>`: no name, no amount (A09).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from loan_manager.application.errors import StaleVersionError
from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.write_lock import lock_for_write

logger = logging.getLogger(__name__)


class PurgeExpiredReports:
    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._uow_factory = uow_factory
        self._clock = clock or SystemClock()

    def execute(self, now: datetime | None = None) -> list[str]:
        """Delete every report with `expires_at` at or before `now` (default: the clock's now).
        Returns the ids deleted, oldest expiry first."""
        moment = now or self._clock.now()
        with self._uow_factory() as uow:
            candidates = uow.reports.expired_report_ids(moment)
        deleted: list[str] = []
        for report_id in candidates:
            with self._uow_factory() as uow:
                lock_for_write(uow)
                try:
                    gone = uow.reports.delete_if_expired(report_id, moment)
                except StaleVersionError:  # a decision landed between the read and the DELETE
                    gone = False
                if not gone:
                    continue  # decided (or deleted) since the list was read: not ours to delete
                uow.commit()
            deleted.append(report_id)
            logger.warning("report_expired report=%s", report_id)
        return deleted


def purge_expired_reports(uow_factory: Callable, clock: Clock | None = None) -> list[str]:
    """`PurgeExpiredReports(uow_factory, clock).execute()`: the call a host makes."""
    return PurgeExpiredReports(uow_factory, clock).execute()
