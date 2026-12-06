"""`/api/reports`: the report list and a report's records (wave 2b, lane R2; KCH-122, KCH-127).

Every signed-in role (owner, bookkeeper, viewer) may read (decision Q19). The ledger table
`reports` is the approval queue (Q2). Statuses are the four API words (Q3), plus `all` on the list.

Wave 3 (lane W-C): `POST /api/reports` generates a Pending report (R5.4) and `PATCH
.../records/{record_id}` edits one record of a Pending report (R5.7), for an owner or a
bookkeeper (a viewer gets 403). There is no submit route (Q45): generating queues it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import Enum
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query, Response

from loan_manager.api.concurrency import WRITE_ERRORS, IfMatchDep, etag_for
from loan_manager.api.deps import BookkeeperDep, ContainerDep, CursorsDep, PrincipalDep
from loan_manager.api.models.approvals import (
    MODE_NOT_MODIFIABLE,
    NOT_PENDING,
    ApprovalProblem,
    refusal_response,
)
from loan_manager.api.models.calculations import (
    GenerateReportRequest,
    RecordPatch,
    RecordsSave,
    ReportCreated,
)
from loan_manager.api.models.common import Page, Problem
from loan_manager.api.models.reports import (
    NOT_FOUND,
    READ_ERRORS,
    ApiReportStatus,
    ApprovalResponse,
    ReportSummary,
    approval_response,
    report_summary,
    to_stored_status,
)
from loan_manager.api.routers.calculations import to_request_dto
from loan_manager.application.dtos.report_dto import (
    ReportDTO,
    ReportRecordDTO,
    ReportRecordUpdateDTO,
)
from loan_manager.application.interfaces.identity import Role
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
    ReportNotFoundError,
    ReportNotModifiableError,
    ReportNotPendingError,
    UnknownLoansError,
)
from loan_manager.application.use_cases.reports.update_report_records import (
    RecordChange,
    UpdateReportRecords,
)

router = APIRouter(prefix="/api/reports", tags=["reports"])


def role_lookup(container: Any) -> Callable[[str | None], Role | None]:
    """`user id -> the role that user holds now`, from `memberships` (Q98). A person with no
    active membership, or no id, has none. Only a role leaves here, never an email or a name."""

    def role_of(user_id: str | None) -> Role | None:
        if not user_id:
            return None
        membership = container.memberships().for_user(user_id)
        return membership.role if membership is not None and membership.active else None

    return role_of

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


@router.put(
    "/{report_id}/records",
    response_model=ApprovalResponse,
    responses={
        **_WRITE_AUTH,
        **WRITE_ERRORS,
        200: {
            "description": "The report with its records, as `GET /api/approvals/{id}` gives it",
            "headers": {
                "ETag": {
                    "description": 'The report\'s new version as `"v<n>"`',
                    "schema": {"type": "string"},
                }
            },
        },
        404: {"model": Problem, "description": "No report with that id"},
        409: {
            "model": ApprovalProblem,
            "description": "`edit_conflict`: the report changed since it was read "
            "(`current_version` says to what). `not_pending`: it was decided already. "
            "`mode_not_modifiable`: it is a Create, Update, Delete or Replace report",
        },
        422: {
            "model": Problem,
            "description": "The body is not valid, or a row is not in this report",
        },
    },
)
def save_report_records(
    report_id: ReportIdPath,
    body: RecordsSave,
    response: Response,
    container: ContainerDep,
    principal: BookkeeperDep,
    version: IfMatchDep,
) -> Any:
    """Modify a pending report: save the Period, Unit and TDS of its rows, all or none (Q69).
    `If-Match` names the REPORT's version. Each changed row's interest, commission, TDS amount,
    cheque and new dates are worked out again; the rates never change here (Q78). Period 0 is
    "Same day" (Q67). A report whose rows mix months and days becomes Both (Q71). The first change
    of a row keeps what it said before, as `original_period`, `original_unit` and `original_tds`
    (Q70). Owner and bookkeeper only; a viewer is refused before `If-Match` is read."""
    changes = [
        RecordChange(
            record_id=row.record_id,
            extension_period=row.extension_period,
            extension_period_unit=row.extension_period_unit,
            tds_flag=row.tds_flag,
        )
        for row in body.rows
    ]
    try:
        report = UpdateReportRecords(container.get_uow).execute(
            report_id, changes, version, modified_by=principal.user_id
        )
    except ReportNotFoundError:
        raise HTTPException(status_code=404) from None
    except RecordNotFoundError:
        raise HTTPException(status_code=422) from None
    except ReportNotPendingError:
        return refusal_response(
            NOT_PENDING, title="Only a pending report can be modified"
        )
    except ReportNotModifiableError:
        return refusal_response(MODE_NOT_MODIFIABLE)
    response.headers["ETag"] = etag_for(report.row_version)
    return approval_response(report, role_lookup(container))
