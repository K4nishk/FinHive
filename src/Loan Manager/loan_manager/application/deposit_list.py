"""The security use cases, pointed at the Deposits list (Q209).

Create, read, edit, delete, extend, import and export are the same rules for both lists, so they
are the same use cases. `deposit_uow(uow_factory)` gives each of them a unit of work whose
"records" (`.securities`) are the deposits and whose counter is the deposits' counter. A use case
opened on it cannot reach a security, and one opened on the plain factory cannot reach a deposit.
Deposits have no reports and no history yet: the first reads as empty, the second is absent.
"""

from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.interfaces.unit_of_work import IUnitOfWork
from loan_manager.application.write_lock import lock_for_write


class _NoReports:
    """No report names a deposit. Anything but these two reads is an error, not a silent no-op."""

    def get_all_pending(self) -> list:
        return []

    def get_pending_reference_ids(self) -> set[str]:
        return set()


class DepositListUnitOfWork(IUnitOfWork):
    def __init__(self, uow: IUnitOfWork) -> None:
        self._uow = uow
        self.securities = uow.deposits
        self.security_meta = uow.deposit_meta
        self.reports = _NoReports()
        self.history = None

    def __enter__(self) -> DepositListUnitOfWork:
        self._uow.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._uow.__exit__(exc_type, exc_val, exc_tb)

    def lock_for_write(self) -> None:
        lock_for_write(self._uow)

    def commit(self) -> None:
        self._uow.commit()

    def rollback(self) -> None:
        self._uow.rollback()


def deposit_uow(uow_factory: Callable) -> Callable[[], DepositListUnitOfWork]:
    return lambda: DepositListUnitOfWork(uow_factory())
