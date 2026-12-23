from __future__ import annotations

from typing import Callable

from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.write_lock import lock_for_write
from loan_manager.domain.services.status_engine import StatusEngine


class RecomputeAllStatuses:
    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._uow_factory = uow_factory
        self._clock = clock or SystemClock()

    def execute(self) -> int:
        """Recompute statuses for all active securities, and for the deposits (Q209). Returns the
        count of updated SECURITIES, which is what its callers report."""
        today = self._clock.today()

        with self._uow_factory() as uow:
            # A service runs this while people write: nobody may change a row between the read
            # and the update. The write lock does that on SQLite; on PostgreSQL an edit does not
            # take that lock, so the rows are locked as they are read.
            lock_for_write(uow)
            changed = self._recompute(uow.securities, today)
            # A unit of work without a Deposits list (a test's double) has nothing more to do.
            deposits = getattr(uow, "deposits", None)
            deposits_changed = self._recompute(deposits, today) if deposits is not None else 0
            if changed or deposits_changed:
                uow.commit()
                uow.commit()

        return changed

    @staticmethod
    def _recompute(records, today) -> int:
        updates = []
        read = getattr(records, "get_all_active_for_update", records.get_all_active)
        for record in read():
            new_status = StatusEngine.compute(record.giving_date, record.due_date, today)
            if new_status != record.status:
                updates.append((str(record.reference_id), new_status))
        if updates:
            records.bulk_update_status(updates)
        return len(updates)
