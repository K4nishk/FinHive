"""Delete a decided report for good (wave 4, lane DEL; decisions Q117, Q119).

Only an approved, rejected or reverted report: a pending one must be rejected first. The report
and its records are deleted; the securities are not touched, so an approved report's new dates stay.
The caller checks who may do it (the owner only, on the server) and writes the security log
line, because it knows the role.
"""

from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.errors import StaleVersionError
from loan_manager.application.use_cases.reports.report_errors import (
    ReportNotFoundError,
    ReportStillPendingError,
)
from loan_manager.application.write_lock import lock_for_write
from loan_manager.domain.value_objects.status import ReportStatus


class DeleteReport:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, report_id: str, expected_version: int) -> None:
        """Raises `ReportNotFoundError` (no such report), `StaleVersionError` (it changed since
        it was read, `expected_version` is old) or `ReportStillPendingError`."""
        with self._uow_factory() as uow:
            lock_for_write(uow)  # read and delete in one locked transaction
            report = uow.reports.get_by_report_id(report_id)
            if report is None:
                raise ReportNotFoundError()
            if report.row_version != expected_version:
                raise StaleVersionError(report.row_version)
            if report.status == ReportStatus.PENDING:
                raise ReportStillPendingError()
            if not uow.reports.delete(report_id, expected_version):
                raise ReportNotFoundError()  # pragma: no cover - gone under the write lock
            uow.commit()
