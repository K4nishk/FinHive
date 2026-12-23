"""Request and response models of the approval actions (wave 3, lane W-A; KCH-122, KCH-180).

Approve, reject and revert (R5.10 to R5.12) act on `reports`, the one approval queue (Q2). The
API speaks the four status words of Q3, so a declined report is `rejected` here.

Nothing in a body holds a name, a group or an amount: a conflict lists reference ids and report
ids only (rule 9).
"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from loan_manager.api.models.common import Problem
from loan_manager.api.models.reports import ApiReportStatus

APPROVAL_ACTION_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Only the owner can approve, reject or revert"},
    404: {"model": Problem, "description": "No report with that id"},
}


class ApproveRequest(BaseModel):
    """The body of an approve. It may be left out; `force` answers the 409 conflicts."""

    model_config = ConfigDict(extra="forbid")

    # Strict: a string such as "yes" or the number 1 must not approve past a conflict.
    force: StrictBool = Field(
        default=False,
        description="Approve although another pending report shares a security or a security in the "
        "report was deleted",
    )


class SharedSecurity(BaseModel):
    """A security this report shares with other pending reports (approving one makes the others
    stale)."""

    reference_id: str
    report_ids: list[str]


class ApprovalConflicts(BaseModel):
    """What stands in the way of an approve or a revert. Reference ids and report ids only."""

    shared_with_pending: list[SharedSecurity] = Field(default_factory=list)
    deleted_reference_ids: list[str] = Field(default_factory=list)
    inactive_reference_ids: list[str] = Field(default_factory=list)
    changed_reference_ids: list[str] = Field(default_factory=list)


class ApprovalProblem(Problem):
    """A 409 of an approval action: the usual problem body plus the conflicts, when there are
    any. `code` says which refusal it is."""

    conflicts: ApprovalConflicts | None = None


class ApprovalActionResult(BaseModel):
    """The outcome of a reject or a revert: the report's status and version as they stand now.
    The version is also the `ETag` of the response."""

    report_id: str
    status: ApiReportStatus
    row_version: int


class ApproveResult(ApprovalActionResult):
    """The outcome of an approve. `overridden` is what `force` went past (empty otherwise)."""

    overridden: ApprovalConflicts = Field(default_factory=ApprovalConflicts)


# `code` of a 409 that is not the stale `edit_conflict` of the platform.
NOT_PENDING = "not_pending"
# A Modify on a Create, Update, Delete, Replace or Paid-off report
MODE_NOT_MODIFIABLE = "mode_not_modifiable"
APPROVAL_CONFLICTS = "approval_conflicts"
SECURITIES_NOT_ACTIVE = "securities_not_active"

_TITLES = {
    NOT_PENDING: "Only a pending report can be approved or rejected",
    MODE_NOT_MODIFIABLE: "Only a Monthly, Daily or Both report can be modified",
    APPROVAL_CONFLICTS: "Another pending report shares a security, or a security was deleted",
    SECURITIES_NOT_ACTIVE: "A security in this report is no longer active",
    # the reasons UndoApprovedReport gives
    "not_approved": "Only an approved report can be reverted",
    "paidoff_not_undoable": "A paid-off report cannot be reverted",
    "unrecognized_report_mode": "This kind of report cannot be reverted",
    "changed_since_approval": "A security changed after the approval",
}


def refusal_response(
    code: str, conflicts: ApprovalConflicts | None = None, title: str | None = None
) -> JSONResponse:
    """The 409 for a refused approval action (or a refused Modify save), as
    `application/problem+json`. `title` replaces the code's usual one."""
    body = ApprovalProblem(
        title=title or _TITLES.get(code, "The action was refused"),
        status=409,
        code=code,
        conflicts=conflicts,
    )
    content = body.model_dump()
    for optional in ("errors", "current_version", "conflicts"):
        if content.get(optional) is None:
            content.pop(optional, None)
    return JSONResponse(status_code=409, content=content, media_type="application/problem+json")
