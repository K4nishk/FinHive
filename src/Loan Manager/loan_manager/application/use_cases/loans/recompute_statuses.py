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
        """Recompute statuses for all active loans. Returns count of updated loans."""
        today = self._clock.today()

        with self._uow_factory() as uow:
            # A service runs this while people write: nobody may change a loan between the read
            # and the update. The write lock does that on SQLite; on PostgreSQL an edit does not
            # take that lock, so the rows are locked as they are read.
            lock_for_write(uow)
            read = getattr(uow.loans, "get_all_active_for_update", uow.loans.get_all_active)
            loans = read()
            updates = []

            for loan in loans:
                new_status = StatusEngine.compute(loan.giving_date, loan.due_date, today)
                if new_status != loan.status:
                    updates.append((str(loan.reference_id), new_status))

            if updates:
                uow.loans.bulk_update_status(updates)
                uow.commit()

        return len(updates)
