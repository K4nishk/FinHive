"""Read-only report listings for the API (wave 2b, lane R2).

`ListReports` pages the approval queue by status, newest first. Pending reports go through
`GetPendingReports` (so each carries its conflict_ref_ids); every other status reads the
repository one page at a time. `GetReportById` loads one report, with conflicts when pending.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from loan_manager.application.dtos.report_dto import ReportDTO
from loan_manager.application.use_cases.reports.get_reports import (
    GetPendingReports,
    report_to_dto,
)
from loan_manager.domain.value_objects.status import ReportStatus

ReportKey = tuple[datetime, int]


def _key(dto: ReportDTO) -> ReportKey:
    return (dto.updated_at, dto.id or 0)


class ListReports:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(
        self, status: ReportStatus | None, limit: int, after: ReportKey | None = None
    ) -> list[ReportDTO]:
        """Up to `limit` reports, newest first, strictly after the (updated_at, id) key.
        `status=None` lists every status."""
        if status is ReportStatus.PENDING:
            rows = sorted(GetPendingReports(self._uow_factory).execute(), key=_key, reverse=True)
            if after is not None:
                rows = [r for r in rows if _key(r) < after]
            return rows[:limit]
        with self._uow_factory() as uow:
            reports = uow.reports.get_page_by_status(status, limit, after)
        return [report_to_dto(r) for r in reports]


class GetReportById:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, report_id: str) -> ReportDTO | None:
        with self._uow_factory() as uow:
            report = uow.reports.get_by_report_id(report_id)
        if report is None:
            return None
        if report.status is ReportStatus.PENDING:
            for dto in GetPendingReports(self._uow_factory).execute():
                if dto.report_id == report_id:
                    return dto
        return report_to_dto(report)
