"""Request and response models of the loan read routes (wave 2b, lane R1)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from loan_manager.application.dtos.loan_read_dto import FacetField, SortField
from loan_manager.domain.value_objects.status import LoanStatus


class LoanSummary(BaseModel):
    reference_id: str
    borrower_name: str
    borrower_group: str
    depositor_name: str
    depositor_group: str | None
    amount: int
    giving_date: date
    due_period: int | None
    due_date: date | None
    status: LoanStatus
    # KCH-121, Q43: the loan's version. The detail route also sends it as the `ETag` header.
    row_version: int


class LoanDetail(LoanSummary):
    is_active: bool
    created_at: datetime
    updated_at: datetime
    paidoff_pending: bool


class LoanSearchRequest(BaseModel):
    """The filters of `POST /api/loans/search`. Names and groups are exact matches (lower-cased);
    they travel in this body, never in a URL (decision Q36)."""

    borrower_name: str | None = Field(default=None, max_length=200)
    borrower_group: str | None = Field(default=None, max_length=200)
    depositor_name: str | None = Field(default=None, max_length=200)
    depositor_group: str | None = Field(default=None, max_length=200)
    status: LoanStatus | None = None
    due_from: date | None = None
    due_to: date | None = None
    giving_from: date | None = None
    giving_to: date | None = None
    due_month: list[Annotated[int, Field(ge=1, le=12)]] | None = Field(default=None, max_length=12)
    sort: SortField = "reference_id"
    order: Literal["asc", "desc"] = "asc"


class FacetsResponse(BaseModel):
    field: FacetField
    kind: Literal["values", "dates"]
    values: list[str | int] | None = None
    years: dict[str, list[int]] | None = None
    has_blank: bool


class LookupEntry(BaseModel):
    value: str
    group: str | None = None  # the borrower or depositor group of a name; None for a group


class LookupResponse(BaseModel):
    field: str
    values: list[LookupEntry]
