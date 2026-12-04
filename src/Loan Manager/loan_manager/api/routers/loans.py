"""Loan reads: list, search, detail, facets (wave 2b, lane R1; KCH-118 read half).

Every role may read (decisions Q8, Q19): the routes take `PrincipalDep`, which gives 401
with no token. Names and groups never go in a query string (Q36): the list takes only
non-NPI filters, and `POST /api/loans/search` takes the name and group filters in its body.
A route parses, calls a use case and maps its DTO; no rule lives here.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Response

from loan_manager.api.concurrency import etag_for
from loan_manager.api.deps import ContainerDep, CursorsDep, PrincipalDep
from loan_manager.api.models.common import Page, Problem
from loan_manager.api.models.loans import (
    FacetsResponse,
    LoanDetail,
    LoanSearchRequest,
    LoanSummary,
)
from loan_manager.application.dtos.loan_dto import LoanFilterDTO
from loan_manager.application.dtos.loan_read_dto import (
    FacetField,
    LoanPageQueryDTO,
    SortField,
)
from loan_manager.application.use_cases.loans.get_loan import GetLoan
from loan_manager.application.use_cases.loans.get_loan_facets import GetLoanFacets
from loan_manager.application.use_cases.loans.get_loan_page import GetLoanPage
from loan_manager.domain.value_objects.status import LoanStatus

router = APIRouter(prefix="/api/loans", tags=["loans"])

_ERRORS = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "No access to this organisation"},
}
_LIST_ERRORS = {
    **_ERRORS,
    400: {"model": Problem, "description": "The cursor is not valid for this request"},
}
_NOT_FOUND = {404: {"model": Problem, "description": "No loan with this reference id"}}

LimitQuery = Annotated[int, Query(ge=1, le=500)]
CursorQuery = Annotated[str | None, Query(max_length=512)]


def _page(
    container,
    cursors,
    *,
    filters: LoanFilterDTO,
    status: LoanStatus | None,
    due_from: date | None,
    due_to: date | None,
    giving_from: date | None,
    giving_to: date | None,
    sort: SortField,
    order: str,
    limit: int,
    cursor: str | None,
) -> Page[LoanSummary]:
    # EVERY parameter that changes which rows come back or in what order is bound into the
    # cursor, names and groups included (the binding is signed, never written into the cursor).
    bound = {
        "borrower_name": filters.borrower_name,
        "borrower_group": filters.borrower_group,
        "depositor_name": filters.depositor_name,
        "depositor_group": filters.depositor_group,
        "due_month": sorted(filters.by_months) if filters.by_months else None,
        "status": status.value if status else None,
        "due_from": due_from.isoformat() if due_from else None,
        "due_to": due_to.isoformat() if due_to else None,
        "giving_from": giving_from.isoformat() if giving_from else None,
        "giving_to": giving_to.isoformat() if giving_to else None,
        "sort": sort,
        "order": order,
    }
    after = cursors.decode(cursor, **bound)
    result = GetLoanPage(container.get_uow, container.clock).execute(
        LoanPageQueryDTO(
            filters=filters,
            status=status,
            due_from=due_from,
            due_to=due_to,
            giving_from=giving_from,
            giving_to=giving_to,
            sort=sort,
            descending=order == "desc",
            limit=limit,
            after_ref=str(after["ref"]) if after else None,
            after_offset=int(after["off"]) if after else 0,
        )
    )
    next_cursor = None
    if result.has_more and result.items:
        # A KEY and a count, never a name or an amount: a cursor travels in a URL.
        offset = (int(after["off"]) if after else 0) + len(result.items)
        next_cursor = cursors.encode({"ref": result.items[-1].reference_id, "off": offset}, **bound)
    return Page[LoanSummary](
        items=[
            LoanSummary(**x.model_dump(include=set(LoanSummary.model_fields))) for x in result.items
        ],
        total=result.total,
        next_cursor=next_cursor,
    )


@router.get("", response_model=Page[LoanSummary], responses=_LIST_ERRORS)
def list_loans(
    container: ContainerDep,
    principal: PrincipalDep,
    cursors: CursorsDep,
    status: LoanStatus | None = None,
    due_from: date | None = None,
    due_to: date | None = None,
    giving_from: date | None = None,
    giving_to: date | None = None,
    due_month: Annotated[
        list[Annotated[int, Query(ge=1, le=12)]] | None, Query(max_length=12)
    ] = None,
    sort: SortField = "reference_id",
    order: Literal["asc", "desc"] = "asc",
    limit: LimitQuery = 100,
    cursor: CursorQuery = None,
) -> Page[LoanSummary]:
    """Active loans, one page. Only non-NPI filters; names and groups: `POST /api/loans/search`."""
    return _page(
        container,
        cursors,
        filters=LoanFilterDTO(by_months=due_month or None),
        status=status,
        due_from=due_from,
        due_to=due_to,
        giving_from=giving_from,
        giving_to=giving_to,
        sort=sort,
        order=order,
        limit=limit,
        cursor=cursor,
    )


@router.post("/search", response_model=Page[LoanSummary], responses=_LIST_ERRORS)
def search_loans(
    body: LoanSearchRequest,
    container: ContainerDep,
    principal: PrincipalDep,
    cursors: CursorsDep,
    limit: LimitQuery = 100,
    cursor: CursorQuery = None,
) -> Page[LoanSummary]:
    """The list with name and group filters in the JSON body (Q36). It reads; it changes nothing."""
    filters = LoanFilterDTO(
        borrower_name=(body.borrower_name or "").strip().lower() or None,
        borrower_group=(body.borrower_group or "").strip().lower() or None,
        depositor_name=(body.depositor_name or "").strip().lower() or None,
        depositor_group=(body.depositor_group or "").strip().lower() or None,
        by_months=body.due_month or None,
    )
    return _page(
        container,
        cursors,
        filters=filters,
        status=body.status,
        due_from=body.due_from,
        due_to=body.due_to,
        giving_from=body.giving_from,
        giving_to=body.giving_to,
        sort=body.sort,
        order=body.order,
        limit=limit,
        cursor=cursor,
    )


# Declared before `/{reference_id}`, or "facets" would be read as a reference id.
@router.get("/facets", response_model=FacetsResponse, responses=_ERRORS)
def loan_facets(
    field: FacetField, container: ContainerDep, principal: PrincipalDep
) -> FacetsResponse:
    """Distinct values of one column of the active loans, for the grid's column filters."""
    dto = GetLoanFacets(container.get_uow).execute(field)
    return FacetsResponse(**dto.model_dump())


_ETAG_HEADER = {
    200: {
        "description": "The loan",
        "headers": {
            "ETag": {
                "description": 'The loan\'s version as `"v<n>"`: the `If-Match` of a later write',
                "schema": {"type": "string"},
            }
        },
    }
}


@router.get(
    "/{reference_id}",
    response_model=LoanDetail,
    responses={**_ERRORS, **_NOT_FOUND, **_ETAG_HEADER},
)
def read_loan(
    reference_id: Annotated[str, Path(max_length=40)],
    container: ContainerDep,
    principal: PrincipalDep,
    response: Response,
) -> LoanDetail:
    dto = GetLoan(container.get_uow).execute(reference_id)
    if dto is None:
        raise HTTPException(status_code=404)
    response.headers["ETag"] = etag_for(dto.row_version)  # the If-Match of a later write
    return LoanDetail(**dto.model_dump(exclude={"id"}))
