"""`/api/approvals`: the approval queue, read side (wave 2b, lane R2; KCH-122).

`reports` is the one approval queue (decision Q2), so an approval's id is its report id. Every
signed-in role may read, a viewer included (Q19). Approve, reject and revert are wave 3 and
will refuse a viewer with 403.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from loan_manager.api.deps import ContainerDep, CursorsDep, PrincipalDep
from loan_manager.api.models.common import Page
from loan_manager.api.models.reports import (
    NOT_FOUND,
    READ_ERRORS,
    ApiReportStatus,
    ApprovalResponse,
    ApprovalSummary,
    approval_response,
    approval_summary,
)
from loan_manager.api.routers.reports import ReportIdPath, fetch_report_page
from loan_manager.application.use_cases.reports.read_reports import GetReportById

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


@router.get("", response_model=Page[ApprovalSummary], responses=READ_ERRORS)
def list_approvals(
    container: ContainerDep,
    cursors: CursorsDep,
    principal: PrincipalDep,
    status: ApiReportStatus = ApiReportStatus.PENDING,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[ApprovalSummary]:
    rows, next_cursor = fetch_report_page(container, cursors, status, cursor, limit)
    return Page(items=[approval_summary(r) for r in rows], next_cursor=next_cursor)


@router.get(
    "/{report_id}",
    response_model=ApprovalResponse,
    responses={**READ_ERRORS, **NOT_FOUND},
)
def read_approval(
    report_id: ReportIdPath, container: ContainerDep, principal: PrincipalDep
) -> ApprovalResponse:
    report = GetReportById(container.get_uow).execute(report_id)
    if report is None:
        raise HTTPException(status_code=404)
    return approval_response(report)
