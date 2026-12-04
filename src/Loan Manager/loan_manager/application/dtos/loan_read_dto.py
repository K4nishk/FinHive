"""DTOs of the loan read use cases (wave 2b, lane R1)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from loan_manager.application.dtos.loan_dto import LoanDTO, LoanFilterDTO
from loan_manager.domain.value_objects.status import LoanStatus

SORT_FIELDS = (
    "reference_id",
    "giving_date",
    "due_date",
    "amount",
    "status",
    "borrower_name",
    "borrower_group",
    "depositor_name",
    "depositor_group",
)
SortField = Literal[
    "reference_id",
    "giving_date",
    "due_date",
    "amount",
    "status",
    "borrower_name",
    "borrower_group",
    "depositor_name",
    "depositor_group",
]

FACET_FIELDS = (
    "status",
    "borrower_name",
    "borrower_group",
    "depositor_name",
    "depositor_group",
    "amount",
    "giving_date",
    "due_date",
)
FacetField = Literal[
    "status",
    "borrower_name",
    "borrower_group",
    "depositor_name",
    "depositor_group",
    "amount",
    "giving_date",
    "due_date",
]
DATE_FACETS = ("giving_date", "due_date")

# The fields `/api/lookups/{field}` serves. Anything else is a 404: `get_unique_values`
# would answer for any mapped column, ciphertext columns included.
LOOKUP_FIELDS = ("borrower_name", "borrower_group", "depositor_name", "depositor_group")
# The group each name field carries (R1.4: fill in the group when a known name is typed).
LOOKUP_GROUP_OF = {"borrower_name": "borrower_group", "depositor_name": "depositor_group"}


class LookupEntryDTO(BaseModel):
    value: str
    group: str | None = None


class LoanPageQueryDTO(BaseModel):
    """What one page of the loan list asks for. The name and group filters are exact
    (blind-index) matches, the same as `GetAllLoans`."""

    filters: LoanFilterDTO = Field(default_factory=LoanFilterDTO)
    status: LoanStatus | None = None
    due_from: date | None = None
    due_to: date | None = None
    giving_from: date | None = None
    giving_to: date | None = None
    sort: SortField = "reference_id"
    descending: bool = False
    limit: int = Field(default=100, ge=1)
    after_ref: str | None = None  # position: the last row of the previous page
    after_offset: int = Field(default=0, ge=0)  # used when `after_ref` is gone


class LoanPageDTO(BaseModel):
    items: list[LoanDTO]
    total: int
    has_more: bool


class LoanDetailDTO(LoanDTO):
    paidoff_pending: bool = False


class LoanFacetsDTO(BaseModel):
    field: str
    kind: Literal["values", "dates"]
    values: list[str | int] | None = None
    years: dict[str, list[int]] | None = None
    has_blank: bool = False
