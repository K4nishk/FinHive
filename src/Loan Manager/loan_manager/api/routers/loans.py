"""Loan reads (wave 2b, lane R1; KCH-118 read half) and writes (wave 3, lane W-L).

Every role may read (decisions Q8, Q19): the routes take `PrincipalDep`, which gives 401
with no token. Names and groups never go in a query string (Q36): the list takes only
non-NPI filters, and `POST /api/loans/search` takes the name and group filters in its body.

Writes (ARD section 8, Q44): the owner and the bookkeeper may write, a viewer gets 403 on
every write route. An edit or a delete of one loan takes `If-Match` (Q43): no header is 428,
a stale one 409 `edit_conflict`. A change that waits for the owner (a bulk delete, a bulk
extend, a paid-off) goes through the approval queue (`reports`, Q2) and answers 202 or 201
with the report id. A route parses, calls a use case and maps its DTO or its refusal; no rule
lives here.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Path, Query, Response
from fastapi.responses import StreamingResponse

from loan_manager.api.concurrency import WRITE_ERRORS, IfMatchDep, etag_for, require_if_match
from loan_manager.api.deps import BookkeeperDep, ContainerDep, CursorsDep, PrincipalDep
from loan_manager.api.errors import problem_response
from loan_manager.api.models.common import (
    ACCEPTED_RESPONSES,
    FieldProblem,
    Page,
    PendingApproval,
    Problem,
    accepted_for_approval,
)
from loan_manager.api.models.loans import (
    BulkDeleteRequest,
    ExtendRequest,
    FacetsResponse,
    LoanCreateRequest,
    LoanDetail,
    LoanPatchRequest,
    LoanSearchRequest,
    LoanSummary,
    PaidOffRequest,
    PaidOffResponse,
)
from loan_manager.application.dtos.loan_dto import (
    ExtendLoanDTO,
    LoanCreateDTO,
    LoanDTO,
    LoanFilterDTO,
    LoanUpdateDTO,
    PaidOffRequestDTO,
)
from loan_manager.application.dtos.loan_read_dto import (
    FacetField,
    LoanPageQueryDTO,
    SortField,
)
from loan_manager.application.loan_errors import LoanWriteRefused
from loan_manager.application.use_cases.data.export_loans import CSV_TYPE, XLSX_TYPE, ExportLoans
from loan_manager.application.use_cases.loans.create_loan import CreateLoan
from loan_manager.application.use_cases.loans.delete_loan import DeleteLoan
from loan_manager.application.use_cases.loans.extend_loan import ExtendLoan
from loan_manager.application.use_cases.loans.get_loan import GetLoan
from loan_manager.application.use_cases.loans.get_loan_facets import GetLoanFacets
from loan_manager.application.use_cases.loans.get_loan_page import GetLoanPage
from loan_manager.application.use_cases.loans.mark_paidoff import MarkPaidOff
from loan_manager.application.use_cases.loans.propose_bulk_extend import ProposeBulkExtend
from loan_manager.application.use_cases.loans.propose_loan_deletion import ProposeLoanDeletion
from loan_manager.application.use_cases.loans.update_loan import UpdateLoan
from loan_manager.domain.errors import ReferenceIdUnavailableError
from loan_manager.domain.services.reference_id_service import ReferenceIdService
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
_FILE = {"type": "string", "format": "binary"}

# Q50 (accepted 2026-12-04): DELETE and bulk delete refuse an archived (paid-off) loan, 409
# `loan_not_active`, as every other write does. The desktop's own delete is a different call and
# is unchanged. This is the ONE switch: False lets the API delete an archived loan again.
REFUSE_ARCHIVED_DELETES = True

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


# ---- the export, then the writes: the fixed paths, declared before `/{reference_id}` ---------


@router.get(
    "/export",
    response_class=StreamingResponse,
    responses={
        **_ERRORS,
        200: {
            "description": "A file of the active loans, as an attachment",
            "content": {CSV_TYPE: {"schema": _FILE}, XLSX_TYPE: {"schema": _FILE}},
            "headers": {
                "Content-Disposition": {
                    "schema": {"type": "string"},
                    "description": 'attachment; filename="loans_export_<time>.<csv|xlsx>"',
                }
            },
        },
    },
)
def export_loans(
    principal: PrincipalDep,
    container: ContainerDep,
    file_format: Annotated[Literal["csv", "xlsx"], Query(alias="format")] = "csv",
) -> StreamingResponse:
    """Every active loan as a CSV or XLSX file (R6.2, Q35). Every signed-in role may export, a
    viewer too, as every role may read. A text cell that starts with `=`, `+`, `-`, `@`, a tab or
    a carriage return gets a leading `'`, so a spreadsheet never runs it as a formula (CWE-1236).
    The same writer serves the desktop's export."""
    exported = ExportLoans(container.get_uow).execute(file_format)
    return StreamingResponse(
        iter([exported.data]),
        media_type=exported.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{exported.file_name}"',
            "Content-Length": str(len(exported.data)),
        },
    )


# ---- writes: the fixed paths, declared before `/{reference_id}` -------------------------------

_WRITE_ERRORS = {**_ERRORS, **WRITE_ERRORS}
_REFUSED = {
    404: {"model": Problem, "description": "No loan with this reference id"},
    409: {"model": Problem, "description": "The loan changed since it was read, or is archived"},
    422: {"model": Problem, "description": "The request is refused by a loan rule"},
}
# A refusal that is a 409 (the state of the ledger), with its title; the others are 422s.
_CONFLICTS = {
    "loan_not_active": "This loan is not active",
    "paidoff_already_pending": "A paid-off report for this loan is already waiting",
}
# Where a 422 refusal points: the request field it is about.
_REFUSAL_LOC: dict[str, list[str | int]] = {
    "status_change_refused": ["body", "status"],
    "future_due_date_required": ["body", "due_date"],
    "due_date_mismatch": ["body", "due_date"],
    "new_due_date_required": ["body", "new_due_date"],
    "new_due_date_not_allowed": ["body", "new_due_date"],
    "no_due_date": ["body", "reference_ids"],
}


def _refused(exc: LoanWriteRefused, *, loc: list[str | int] | None = None) -> Response:
    """The answer to a loan rule refusal: 404, 409 or 422, by its stable code. The use case's
    message is never sent (rule 9); a 422 names the field and the code only."""
    if exc.code == "not_found":
        raise HTTPException(status_code=404)
    if exc.code in _CONFLICTS:
        return problem_response(409, exc.code, _CONFLICTS[exc.code])
    where = loc or _REFUSAL_LOC.get(exc.code, ["body"])
    return problem_response(
        422,
        "validation_failed",
        "The request is not valid",
        errors=[FieldProblem(loc=where, code=exc.code)],
    )


def _with_etag(dto: LoanDTO, response: Response) -> LoanDetail:
    response.headers["ETag"] = etag_for(dto.row_version)
    return LoanDetail(**dto.model_dump(exclude={"id"}), paidoff_pending=False)


def _read_back(container, saved: LoanDTO, response: Response) -> LoanDetail:
    """The edit is committed; read the loan back so `paidoff_pending` is the current answer (as
    `GET` gives it), not a guess."""
    detail = GetLoan(container.get_uow).execute(saved.reference_id)
    if detail is None:  # deleted by someone else in the instant between the two calls
        return _with_etag(saved, response)
    response.headers["ETag"] = etag_for(detail.row_version)
    return LoanDetail(**detail.model_dump(exclude={"id"}))


@router.post(
    "",
    response_model=LoanDetail,
    status_code=201,
    responses={
        **_ERRORS,
        503: {"model": Problem, "description": "No free reference id; try again"},
        201: {
            "description": "The new loan; `reference_id` names it, `ETag` is its version",
            "headers": {
                "ETag": {"schema": {"type": "string"}, "description": 'The loan\'s `"v<n>"`'},
                "Location": {"schema": {"type": "string"}, "description": "/api/loans/{ref}"},
            },
        },
    },
)
def create_loan(
    principal: BookkeeperDep, body: LoanCreateRequest, container: ContainerDep, response: Response
):
    """Record a loan (R1.1). The server mints the reference id (R4.1)."""
    dto = LoanCreateDTO(**body.model_dump())
    try:
        created = CreateLoan(
            container.get_uow, ReferenceIdService(), container.event_bus, container.clock
        ).execute(dto)
    except ReferenceIdUnavailableError:
        return problem_response(
            503,
            "reference_id_unavailable",
            "No free reference id; try again",
            headers={"Retry-After": "1"},
        )
    response.headers["Location"] = f"/api/loans/{created.reference_id}"
    return _with_etag(created, response)


@router.post(
    "/bulk-delete",
    response_model=PendingApproval,
    status_code=202,
    responses={
        **_ERRORS,
        **ACCEPTED_RESPONSES,
        404: _REFUSED[404],
        409: {"model": Problem, "description": "A loan is archived (paid off)"},
    },
)
def bulk_delete_loans(principal: BookkeeperDep, body: BulkDeleteRequest, container: ContainerDep):
    """Delete several loans: nothing is deleted yet, a report waits for the owner (Q33). An
    archived loan cannot be named (409)."""
    try:
        report = ProposeLoanDeletion(container.get_uow, container.event_bus).execute(
            body.reference_ids, refuse_archived=REFUSE_ARCHIVED_DELETES
        )
    except LoanWriteRefused as exc:
        return _refused(exc)
    return accepted_for_approval(report.report_id)


_EXTEND_RESPONSES = {
    **_WRITE_ERRORS,
    **ACCEPTED_RESPONSES,
    **_REFUSED,
    200: {
        "model": LoanDetail,
        "description": "One loan, extended at once; `ETag` is its new version",
        "headers": {"ETag": {"schema": {"type": "string"}, "description": '`"v<n>"`'}},
    },
}


@router.post("/extend", response_model=LoanDetail, responses=_EXTEND_RESPONSES)
def extend_loans(
    principal: BookkeeperDep,
    body: ExtendRequest,
    container: ContainerDep,
    response: Response,
    if_match: Annotated[
        str | None, Header(description='Required for ONE loan: its version, as `"v<n>"`')
    ] = None,
):
    """Extend loans (R4.4, D-C). One id: applied at once, with `If-Match` (200). Several ids:
    a report goes to the approval queue (202), the one the agent's batch extend writes."""
    try:
        if len(body.reference_ids) == 1:
            version = require_if_match(if_match)  # 428 when it is missing
            extended = ExtendLoan(container.get_uow, container.event_bus, container.clock).execute(
                body.reference_ids[0],
                ExtendLoanDTO(
                    extension_period=body.extension_period,
                    extension_period_unit=body.extension_period_unit.value,
                    new_due_date=body.new_due_date,
                ),
                version,
                strict=True,
            )
            return _read_back(container, extended, response)
        report = ProposeBulkExtend(container.get_uow, container.event_bus).execute(
            body.reference_ids,
            extension_period=body.extension_period,
            unit=body.extension_period_unit,
            interest_rate=body.interest_rate,
            commission_rate=body.commission_rate,
            tds_flag=body.tds_flag,
        )
    except LoanWriteRefused as exc:
        return _refused(exc)
    return accepted_for_approval(report.report_id)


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


# ---- writes: one loan by reference id ------------------------------------------------------


@router.patch(
    "/{reference_id}",
    response_model=LoanDetail,
    responses={**_WRITE_ERRORS, **_REFUSED},
)
def patch_loan(
    principal: BookkeeperDep,
    reference_id: Annotated[str, Path(max_length=40)],
    body: LoanPatchRequest,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
):
    """Edit fields of one loan (R2.3, R3.1, R3.2, R3.6, R4.2). The server enforces the allowed
    status changes; the reference id is read-only."""
    changes = body.model_dump(exclude={"reference_id"}, exclude_none=True)
    try:
        saved = UpdateLoan(container.get_uow, container.clock).execute(
            reference_id, LoanUpdateDTO(**changes), version, strict=True
        )
    except LoanWriteRefused as exc:
        return _refused(exc)
    return _read_back(container, saved, response)


@router.delete(
    "/{reference_id}",
    status_code=204,
    response_class=Response,
    responses={**_WRITE_ERRORS, 404: _REFUSED[404]},
)
def delete_loan(
    principal: BookkeeperDep,
    reference_id: Annotated[str, Path(max_length=40)],
    version: IfMatchDep,
    container: ContainerDep,
) -> Response:
    """Delete one loan (R4.3, Q44). A loan in a pending report can still be deleted; the
    approval warns later (R5.10). An archived loan is refused (409 `loan_not_active`).
    Deleting several loans: `POST /api/loans/bulk-delete`."""
    try:
        DeleteLoan(container.get_uow).execute(
            reference_id,
            version,
            allow_pending=True,
            refuse_archived=REFUSE_ARCHIVED_DELETES,
        )
    except LoanWriteRefused as exc:
        return _refused(exc)
    return Response(status_code=204)


@router.post(
    "/{reference_id}/paid-off",
    response_model=PaidOffResponse,
    status_code=201,
    responses={
        **_ERRORS,
        404: _REFUSED[404],
        409: _REFUSED[409],
        422: _REFUSED[422],
        201: {
            "description": "A Daily paid-off report now waits for the owner",
            "headers": {
                "Location": {"schema": {"type": "string"}, "description": "/api/approvals/{id}"}
            },
        },
    },
)
def mark_paid_off(
    principal: BookkeeperDep,
    reference_id: Annotated[str, Path(max_length=40)],
    body: PaidOffRequest,
    container: ContainerDep,
    response: Response,
) -> PaidOffResponse:
    """Mark a loan Paidoff (R3.3): a Daily report goes to approval, and the loan is archived
    only when the owner approves. 422 with no due date; 409 when one is already waiting."""
    try:
        report = MarkPaidOff(container.get_uow, container.event_bus).execute(
            reference_id, PaidOffRequestDTO(**body.model_dump())
        )
    except LoanWriteRefused as exc:
        return _refused(exc, loc=["path", "reference_id"])
    response.headers["Location"] = f"/api/approvals/{report.report_id}"
    return PaidOffResponse(report_id=report.report_id)
