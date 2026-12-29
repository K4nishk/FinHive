"""The security use cases, pointed at the Deposits list (Q209).

Create, read, edit, delete, extend, import and export are the same rules for both lists, so they
are the same use cases. `deposit_uow(uow_factory)` gives each of them a unit of work whose
"records" (`.securities`) are the deposits and whose counter is the deposits' counter. A use case
opened on it cannot reach a security, and one opened on the plain factory cannot reach a deposit.
Of the reports it reads only which ones wait; a deposits report is made and decided through the
report use cases. There is no history of deposits yet.
"""

from __future__ import annotations

from collections.abc import Callable

from finhive_app.application.interfaces.unit_of_work import IUnitOfWork
from finhive_app.application.write_lock import lock_for_write
from finhive_app.domain.value_objects.status import CalculationMode, ReportList


class _WaitingReports:
    """The two reads the shared use cases need: is this row in a report that waits? A deposit's id
    starts with its own letter, so a securities report never matches. Anything else is an error,
    not a silent no-op."""

    def __init__(self, reports) -> None:
        self._reports = reports

    def save(self, report):
        """An import's replacements (Q224): a deposits report only."""
        if report.list_name is not ReportList.DEPOSITS:
            raise ValueError("only a deposits report can be written from the Deposits list")
        return self._reports.save(report)

    def get_all_pending(self) -> list:
        return self._reports.get_all_pending()

    def get_pending_reference_ids(self, mode: CalculationMode | None = None) -> set[str]:
        return self._reports.get_pending_reference_ids(mode)


class DepositListUnitOfWork(IUnitOfWork):
    def __init__(self, uow: IUnitOfWork) -> None:
        self._uow = uow
        self.securities = uow.deposits
        self.security_meta = uow.deposit_meta
        self.reports = _WaitingReports(uow.reports)
        self.history = None
        self.report_meta = uow.report_meta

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
