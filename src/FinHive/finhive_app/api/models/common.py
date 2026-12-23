"""Models every API route shares: the error body, the list envelope, `/api/me` and health.

Moved here from `app.py` (wave 2, lane P); `app.py` re-exports every name, so
`from finhive_app.api.app import Problem` keeps working.
"""

from __future__ import annotations

from typing import Generic, Literal, TypeVar

from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from finhive_app.application.interfaces.identity import Role

T = TypeVar("T")


class FieldProblem(BaseModel):
    """One rejected field in a 422 body. `loc` says where (`["query", "amount"]`), `code` says
    why, in pydantic's stable error-type words (`int_parsing`, `missing`). Neither ever holds
    the rejected value."""

    loc: list[str | int]
    code: str


class Problem(BaseModel):
    """Every error body (RFC 9457, application/problem+json). `code` is stable and
    is what clients branch on. `detail` never holds a name, a group or an amount.
    `errors` is an RFC 9457 extension member, present on a 422 only (an empty one is left out
    of the body, so older bodies keep their shape)."""

    type: str = "about:blank"
    title: str
    status: int
    code: str
    detail: str | None = None
    errors: list[FieldProblem] | None = None
    # Extension member of a 409 `edit_conflict` (KCH-121, Q43): the row's CURRENT version, so
    # the client can reload. A number only, never row data. Left out of every other body.
    current_version: int | None = None
    # Extension member of the 409 `edit_conflict` of an Ask FinHive confirm whose security moved on
    # (C3 N8): the SECURITY's current version. `current_version` stays the report's, which `If-
    # Match` names. A number only. Left out of every other body.
    security_version: int | None = None


class PendingApproval(BaseModel):
    """The body of every 202: the change was not made, it waits in the approval queue (an
    owner decides). `report_id` is the approval's id (`reports` is the one queue, decision Q2);
    its URL is the `Location` header. Holds no name, group or amount."""

    report_id: str
    status: Literal["pending"] = "pending"


APPROVAL_PATH = "/api/approvals"
ACCEPTED_RESPONSES: dict[int | str, dict] = {
    202: {
        "model": PendingApproval,
        "description": "Waiting for the owner's approval; `Location` is the approval's URL",
        "headers": {
            "Location": {
                "description": "The approval: /api/approvals/{report_id}",
                "schema": {"type": "string"},
            }
        },
    }
}
"""Pass as `responses=ACCEPTED_RESPONSES` (with `status_code=202`) on a route that queues."""


def accepted_for_approval(report_id: str) -> JSONResponse:
    """The one 202 every queueing route returns: a `PendingApproval` body and a `Location`
    header to `/api/approvals/{report_id}`. A route returns this directly."""
    body = PendingApproval(report_id=report_id)
    return JSONResponse(
        status_code=202,
        content=body.model_dump(),
        headers={"Location": f"{APPROVAL_PATH}/{report_id}"},
    )


class MeResponse(BaseModel):
    user_id: str
    org_id: str
    org_name: str
    role: Role
    features: list[str] = Field(default_factory=list)
    must_change: bool = Field(
        default=False,
        description="A temporary password: every other route is 403 `password_change_required` "
        "until a new password is chosen",
    )


class Page(BaseModel, Generic[T]):
    """Every list response. Cursor paging (ARB design decision 05). `next_cursor` is opaque:
    build it with `finhive_app.api.paging.CursorCodec`, never by hand."""

    items: list[T]
    total: int | None = None
    next_cursor: str | None = None


class HealthResponse(BaseModel):
    status: str  # "ok"
    version: str
    recovery_pending: bool = False
    ledger_revision: str | None = None  # Alembic head the ledger is stamped at; None if unreadable
