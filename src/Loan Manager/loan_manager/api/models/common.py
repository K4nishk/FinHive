"""Models every API route shares: the error body, the list envelope, `/api/me` and health.

Moved here from `app.py` (wave 2, lane P); `app.py` re-exports every name, so
`from loan_manager.api.app import Problem` keeps working.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, Field

from loan_manager.application.interfaces.identity import Role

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


class MeResponse(BaseModel):
    user_id: str
    org_id: str
    org_name: str
    role: Role
    features: list[str] = Field(default_factory=list)


class Page(BaseModel, Generic[T]):
    """Every list response. Cursor paging (ARB design decision 05). `next_cursor` is opaque:
    build it with `loan_manager.api.paging.CursorCodec`, never by hand."""

    items: list[T]
    total: int | None = None
    next_cursor: str | None = None


class HealthResponse(BaseModel):
    status: str  # "ok"
    version: str
    recovery_pending: bool = False
    ledger_revision: str | None = None  # Alembic head the ledger is stamped at; None if unreadable
