"""`/api/reports`: the report list and a report's records (wave 2b, lane R2; KCH-122, KCH-127).

Read-only. Every signed-in role (owner, bookkeeper, viewer) may read (decision Q19). The ledger
table `reports` is the approval queue (Q2). Statuses are the four API words (Q3).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query

from loan_manager.api.deps import ContainerDep, CursorsDep, PrincipalDep
from loan_manager.api.models.common import Page
from loan_manager.api.models.reports import (
    NOT_FOUND,
    READ_ERRORS,
    ApiReportStatus,
    ReportSummary,
    report_summary,
    to_stored_status,
)
from loan_manager.application.dtos.report_dto import ReportDTO, ReportRecordDTO
from loan_manager.application.use_cases.reports.read_reports import (
    GetReportById,
    ListReports,
)

router = APIRouter(prefix="/api/reports", tags=["reports"])

ReportIdPath = Annotated[str, Path(pattern=r"^RPT_\d{8}_\d{1,6}$", max_length=24)]
StatusQuery = Annotated[ApiReportStatus, Query()]
LimitQuery = Annotated[int, Query(ge=1, le=100)]


def fetch_report_page(
    container: Any,
    cursors: Any,
    status: ApiReportStatus,
    cursor: str | None,
    limit: int,
) -> tuple[list[ReportDTO], str | None]:
    """One page of reports plus the next cursor. Shared with the approvals router."""
    after = cursors.decode(cursor, status=status.value)
    key = None
    if after is not None:
        try:
            key = (datetime.fromisoformat(str(after["at"])), int(after["id"]))  # type: ignore[arg-type]
        except (KeyError, ValueError, TypeError):
            # signed by us, so only a bug lands here; treat it as a bad cursor, not a 500
            from loan_manager.api.errors import InvalidCursorError

            raise InvalidCursorError from None
    rows = ListReports(container.get_uow).execute(to_stored_status(status), limit + 1, key)
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if more:
        last = rows[-1]
        next_cursor = cursors.encode(
            {"at": last.updated_at.isoformat(), "id": last.id or 0}, status=status.value
        )
    return rows, next_cursor


@router.get("", response_model=Page[ReportSummary], responses=READ_ERRORS)
def list_reports(
    container: ContainerDep,
    cursors: CursorsDep,
    principal: PrincipalDep,
    status: StatusQuery = ApiReportStatus.PENDING,
    cursor: str | None = None,
    limit: LimitQuery = 50,
) -> Page[ReportSummary]:
    rows, next_cursor = fetch_report_page(container, cursors, status, cursor, limit)
    return Page(items=[report_summary(r) for r in rows], next_cursor=next_cursor)


@router.get(
    "/{report_id}/records",
    response_model=Page[ReportRecordDTO],
    responses={**READ_ERRORS, **NOT_FOUND},
)
def list_report_records(
    report_id: ReportIdPath,
    container: ContainerDep,
    cursors: CursorsDep,
    principal: PrincipalDep,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> Page[ReportRecordDTO]:
    after = cursors.decode(cursor, report_id=report_id)
    report = GetReportById(container.get_uow).execute(report_id)
    if report is None:
        raise HTTPException(status_code=404)
    records = sorted(report.records, key=lambda r: r.id or 0)
    if after is not None:
        try:
            floor = int(after["id"])  # type: ignore[arg-type]
        except (KeyError, ValueError, TypeError):
            from loan_manager.api.errors import InvalidCursorError

            raise InvalidCursorError from None
        records = [r for r in records if (r.id or 0) > floor]
    more = len(records) > limit
    records = records[:limit]
    next_cursor = (
        cursors.encode({"id": records[-1].id or 0}, report_id=report_id) if more else None
    )
    return Page(items=records, next_cursor=next_cursor)
