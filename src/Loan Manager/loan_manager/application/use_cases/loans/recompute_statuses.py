from __future__ import annotations

from typing import Callable

from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.domain.services.status_engine import StatusEngine


class RecomputeAllStatuses:
    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._uow_factory = uow_factory
        self._clock = clock or SystemClock()

    def execute(self) -> int:
        """Recompute statuses for all active loans, and for the deposits (Q209). Returns the
        count of updated LOANS, which is what its callers report."""
        today = self._clock.today()

        with self._uow_factory() as uow:
            changed = self._recompute(uow.loans, today)
            # A unit of work without a Deposits list (a test's double) has nothing more to do.
            deposits = getattr(uow, "deposits", None)
            deposits_changed = self._recompute(deposits, today) if deposits is not None else 0
            if changed or deposits_changed:
                uow.commit()

        return changed

    @staticmethod
    def _recompute(records, today) -> int:
        updates = []
        for record in records.get_all_active():
            new_status = StatusEngine.compute(record.giving_date, record.due_date, today)
            if new_status != record.status:
                updates.append((str(record.reference_id), new_status))
        if updates:
            records.bulk_update_status(updates)
        return len(updates)
