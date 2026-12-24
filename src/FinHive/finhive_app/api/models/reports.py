"""Response models for the report and approval read endpoints (wave 2b, lane R2).

The API speaks four status words (decision Q3): pending, approved, rejected, reverted. The
ledger still stores `Pending`, `Approved`, `Declined`, `Reverted`; `Declined` becomes
`rejected` here, at the edge, and there is no migration.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from finhive_app.api.models.common import Problem
from finhive_app.application.dtos.report_dto import ReportDTO, ReportRecordDTO
from finhive_app.application.interfaces.identity import Role
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ReportActor,
    ReportList,
    ReportStatus,
)


class ApiReportStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVERTED = "reverted"


_STORED_TO_API: dict[ReportStatus, ApiReportStatus] = {
    ReportStatus.PENDING: ApiReportStatus.PENDING,
    ReportStatus.APPROVED: ApiReportStatus.APPROVED,
    ReportStatus.DECLINED: ApiReportStatus.REJECTED,
    ReportStatus.REVERTED: ApiReportStatus.REVERTED,
}
_API_TO_STORED = {api: stored for stored, api in _STORED_TO_API.items()}


def to_api_status(stored: ReportStatus) -> ApiReportStatus:
    return _STORED_TO_API[stored]


def to_stored_status(api: ApiReportStatus) -> ReportStatus:
    return _API_TO_STORED[api]


class ReportSummary(BaseModel):
    """One report in a list. Holds no name, group or amount."""

    report_id: str
    list_name: ReportList = ReportList.SECURITIES
    mode: CalculationMode
    status: ApiReportStatus
    actor: ReportActor
    record_count: int
    # True when any row has a new due date (an extension). A deposits interest report has none
    # (Q211), so a list, which has no rows, can tell the two apart.
    moves_due_dates: bool
    created_at: datetime
    updated_at: datetime
    # Q43: the report's own version. An approve, reject or revert names it in `If-Match`, so
    # the owner decides on what he saw (a record edit after his read raises it: 409).
    row_version: int
    # Q121, Q122 (lane DEL): when the report was approved, rejected or reverted (null while
    # pending, and for a report decided before the upgrade that added it), and when the server
    # deletes it. Both UTC.
    decided_at: datetime | None = None
    expires_at: datetime | None = None


class ApprovalSummary(ReportSummary):
    """A report as the approval queue shows it: with the reference ids it shares with another
    pending report (approving one first would make the other stale)."""

    conflict_ref_ids: list[str] = Field(default_factory=list)


class ApprovalResponse(ApprovalSummary):
    """A report with its records. `modified_by_role` and `decided_by_role` are the role the person
    holds TODAY (from the memberships), not the role they had when they acted; they are null when
    the person has no active membership any more."""

    records: list[ReportRecordDTO]
    # Who last modified the report and who decided it (W-M, Q70, Q98): the ROLE that person
    # holds (owner, bookkeeper or viewer) and when, never an email, a name or a user id (the
    # ledger keeps the ids). A role is null when the person has no active membership any more,
    # and every field is null until the event happens.
    modified_by_role: Role | None = None
    modified_at: datetime | None = None
    decided_by_role: Role | None = None


def report_summary(dto: ReportDTO) -> ReportSummary:
    return ReportSummary(**_head(dto))


def approval_summary(dto: ReportDTO) -> ApprovalSummary:
    return ApprovalSummary(**_head(dto), conflict_ref_ids=dto.conflict_ref_ids)


def approval_response(
    dto: ReportDTO, role_of: Callable[[str | None], Role | None] | None = None
) -> ApprovalResponse:
    """The report as the approval detail. `role_of(user_id)` gives the role a user holds (the
    route passes a lookup in `memberships`); without one the two roles stay null."""
    roles = role_of or (lambda _user_id: None)
    return ApprovalResponse(
        **_head(dto),
        conflict_ref_ids=dto.conflict_ref_ids,
        records=dto.records,
        modified_by_role=roles(dto.modified_by),
        modified_at=dto.modified_at,
        decided_by_role=roles(dto.decided_by),
    )


def _head(dto: ReportDTO) -> dict[str, Any]:
    return {
        "report_id": dto.report_id,
        "list_name": dto.list_name,
        "mode": dto.report_mode,
        "status": to_api_status(dto.status),
        "actor": dto.actor,
        "record_count": len(dto.records),
        "moves_due_dates": any(r.post_extension_due_date for r in dto.records),
        "created_at": dto.created_at,
        "updated_at": dto.updated_at,
        "row_version": dto.row_version,
        "decided_at": dto.decided_at,
        "expires_at": dto.expires_at,
    }


# Descriptions are ours: never an `http.HTTPStatus` phrase (it changes between Pythons).
READ_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": Problem, "description": "Not signed in"},
}
NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": Problem, "description": "No report with that id"},
}
