"""`/api/reports`: the report list and a report's records (wave 2b, lane R2; KCH-122, KCH-127).

Every signed-in role (owner, bookkeeper, viewer) may read (decision Q19). The ledger table
`reports` is the approval queue (Q2). Statuses are the four API words (Q3), plus `all` on the list.

Wave 3 (lane W-C): `POST /api/reports` generates a Pending report (R5.4) and `PATCH
.../records/{record_id}` edits one record of a Pending report (R5.7), for an owner or a
bookkeeper (a viewer gets 403). There is no submit route (Q45): generating queues it.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query, Response

from loan_manager.api.concurrency import WRITE_ERRORS, IfMatchDep, etag_for
from loan_manager.api.deps import BookkeeperDep, ContainerDep, CursorsDep, PrincipalDep
from loan_manager.api.models.calculations import (
    GenerateReportRequest,
    RecordPatch,
    ReportCreated,
)
from loan_manager.api.models.common import Page, Problem
from loan_manager.api.models.reports import (
    NOT_FOUND,
    READ_ERRORS,
    ApiReportStatus,
    ReportSummary,
    report_summary,
    to_stored_status,
)
from loan_manager.api.routers.calculations import to_request_dto
from loan_manager.application.dtos.report_dto import (
    ReportDTO,
    ReportRecordDTO,
    ReportRecordUpdateDTO,
)
from loan_manager.application.use_cases.reports.generate_calculated_report import (
    GenerateCalculatedReport,
)
from loan_manager.application.use_cases.reports.get_reports import UpdateReportRecord
from loan_manager.application.use_cases.reports.read_reports import (
    GetReportById,
    ListReports,
)
from loan_manager.application.use_cases.reports.report_errors import (
    RecordNotFoundError,
    ReportNotPendingError,
    UnknownLoansError,
)

router = APIRouter(prefix="/api/reports", tags=["reports"])

ReportIdPath = Annotated[str, Path(pattern=r"^RPT_\d{8}_\d{1,6}$", max_length=24)]


class ReportListStatus(str, Enum):
    """The four API status words, and `all` for every status (a list only)."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVERTED = "reverted"
    ALL = "all"


StatusQuery = Annotated[ReportListStatus, Query()]
LimitQuery = Annotated[int, Query(ge=1, le=100)]


def fetch_report_page(
    container: Any,
    cursors: Any,
    status: ApiReportStatus | None,
    cursor: str | None,
    limit: int,
) -> tuple[list[ReportDTO], str | None]:
    """One page of reports plus the next cursor. Shared with the approvals router.
    `status=None` lists every status."""
    word = status.value if status is not None else "all"
    after = cursors.decode(cursor, status=word)
    key = None
    if after is not None:
        try:
            key = (datetime.fromisoformat(str(after["at"])), int(after["id"]))  # type: ignore[arg-type]
        except (KeyError, ValueError, TypeError):
            # signed by us, so only a bug lands here; treat it as a bad cursor, not a 500
            from loan_manager.api.errors import InvalidCursorError

            raise InvalidCursorError from None
    stored = to_stored_status(status) if status is not None else None
    rows = ListReports(container.get_uow).execute(stored, limit + 1, key)
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if more:
        last = rows[-1]
        next_cursor = cursors.encode(
            {"at": last.updated_at.isoformat(), "id": last.id or 0}, status=word
        )
    return rows, next_cursor


@router.get("", response_model=Page[ReportSummary], responses=READ_ERRORS)
def list_reports(
    container: ContainerDep,
    cursors: CursorsDep,
    principal: PrincipalDep,
    status: StatusQuery = ReportListStatus.PENDING,
    cursor: str | None = None,
    limit: LimitQuery = 50,
) -> Page[ReportSummary]:
    api_status = None if status is ReportListStatus.ALL else ApiReportStatus(status.value)
    rows, next_cursor = fetch_report_page(container, cursors, api_status, cursor, limit)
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


_WRITE_AUTH: dict[int | str, dict[str, Any]] = {
    **READ_ERRORS,
    403: {"model": Problem, "description": "Your role cannot do this"},
}


@router.post(
    "",
    status_code=201,
    response_model=ReportCreated,
    responses={
        **_WRITE_AUTH,
        422: {"model": Problem, "description": "The request is not valid, or a loan is unknown"},
    },
)
def generate_report(
    body: GenerateReportRequest,
    response: Response,
    container: ContainerDep,
    principal: BookkeeperDep,
) -> ReportCreated:
    """Generate a report into Pending (R5.4). The server works the amounts out from the ledger
    and sets `actor` itself: a signed-in person is the form (FORM), never the agent."""
    ids = [r.reference_id for r in body.records]
    request = to_request_dto(body, body.records, reference_ids=ids)
    try:
        report = GenerateCalculatedReport(container.get_uow, container.event_bus).execute(request)
    except UnknownLoansError:
        raise HTTPException(status_code=422) from None
    response.headers["Location"] = f"/api/approvals/{report.report_id}"
    return ReportCreated(report_id=report.report_id)


@router.patch(
    "/{report_id}/records/{record_id}",
    response_model=ReportRecordDTO,
    responses={
        **_WRITE_AUTH,
        **WRITE_ERRORS,
        404: {"model": Problem, "description": "No such record in that report"},
    },
)
def update_report_record(
    report_id: ReportIdPath,
    record_id: Annotated[int, Path(ge=1, le=2_147_483_647)],
    body: RecordPatch,
    response: Response,
    container: ContainerDep,
    principal: BookkeeperDep,
    version: IfMatchDep,
) -> ReportRecordDTO:
    """Edit one record of a Pending report in line (R5.7). `If-Match` names the record's
    version (`"v<n>"`); a stale one is 409 `edit_conflict`. A report already decided is 409
    `conflict`. The parent report's version goes up with the edit."""
    try:
        record = UpdateReportRecord(container.get_uow).execute(
            report_id,
            record_id,
            ReportRecordUpdateDTO(**body.model_dump(exclude_none=True)),
            expected_version=version,
            require_pending=True,
        )
    except RecordNotFoundError:
        raise HTTPException(status_code=404) from None
    except ReportNotPendingError:
        raise HTTPException(status_code=409) from None
    response.headers["ETag"] = etag_for(record.row_version)
    return record
