"""The Deposits list (wave 5, lane DEPOSITS, Q209): the same rows as the securities, kept apart.

Every route runs the security routes' own use cases on the Deposits unit of work
(`application/deposit_list.py`), so the rules, roles (every role reads, the owner and the
bookkeeper write), `If-Match`, bounds and refusals are those of `/api/securities`. No route here can
reach a security. Extend and paid off make a report that waits for approval (Q222, Q223).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Response
from fastapi.responses import StreamingResponse

from finhive_app.api.models.common import (
    ACCEPTED_RESPONSES,
    FieldProblem,
    Page,
    PendingApproval,
    Problem,
    accepted_for_approval,
)
from finhive_app.api.concurrency import WRITE_ERRORS, IfMatchDep
from finhive_app.api.deps import BookkeeperDep, ContainerDep, CursorsDep, PrincipalDep
from finhive_app.api.errors import problem_response
from finhive_app.api.models.common import Page, Problem
from finhive_app.api.models.securities import (
    DepositExtendRequest,
    FacetsResponse,
    MatchesResponse,
    PaidOffRequest,
    PaidOffResponse,
    SecurityCreateRequest,
    SecurityDetail,
    SecurityPatchRequest,
    SecuritySummary,
)
from finhive_app.api.routers.securities import (
    _ERRORS,
    _ETAG_HEADER,
    _FILE,
    _LIST_ERRORS,
    CursorQuery,
    LimitQuery,
    _page,
    _read_back,
    _refused,
    _with_etag,
)
from finhive_app.application.deposit_list import deposit_uow
from finhive_app.application.dtos.security_dto import (
    PaidOffRequestDTO,
    SecurityCreateDTO,
    SecurityFilterDTO,
    SecurityUpdateDTO,
)
from finhive_app.application.dtos.security_read_dto import FacetField, SortField
from finhive_app.application.security_errors import SecurityWriteRefused
from finhive_app.application.use_cases.data.export_securities import (
    CSV_TYPE,
    XLSX_TYPE,
    ExportSecurities,
)
from finhive_app.application.use_cases.securities.create_security import CreateSecurity
from finhive_app.application.use_cases.securities.delete_security import DeleteSecurity
from finhive_app.application.use_cases.securities.mark_paidoff import MarkPaidOff
from finhive_app.application.use_cases.securities.propose_bulk_extend import (
    ProposeBulkExtend,
)
from finhive_app.application.use_cases.securities.get_matches import GetMatches
from finhive_app.application.use_cases.securities.get_security import GetSecurity
from finhive_app.application.use_cases.securities.get_security_facets import GetSecurityFacets
from finhive_app.application.use_cases.securities.update_security import UpdateSecurity
from finhive_app.domain.errors import ReferenceIdUnavailableError
from finhive_app.domain.services.reference_id_service import DepositReferenceIdService
from finhive_app.domain.value_objects.status import ReportList, SecurityStatus
from finhive_app.infrastructure.security.security_log import DEPOSITS_EXPORTED, note

router = APIRouter(prefix="/api/deposits", tags=["deposits"])

_NOT_FOUND = {404: {"model": Problem, "description": "No deposit with this reference id"}}
_REFUSED = {
    **_NOT_FOUND,
    409: {"model": Problem, "description": "The deposit changed since it was read"},
    422: {"model": Problem, "description": "The request is refused by a rule"},
}
_WRITE_ERRORS = {**_ERRORS, **WRITE_ERRORS}
ReferencePath = Annotated[str, Path(max_length=40)]


@router.get("", response_model=Page[SecuritySummary], responses=_LIST_ERRORS)
def list_deposits(
    container: ContainerDep,
    principal: PrincipalDep,
    cursors: CursorsDep,
    status: SecurityStatus | None = None,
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
) -> Page[SecuritySummary]:
    """The deposits, one page. Only non-NPI filters, as the security list."""
    return _page(
        deposit_uow(container.get_uow),
        container.clock,
        cursors,
        filters=SecurityFilterDTO(by_months=due_month or None),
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


# The fixed paths, declared before `/{reference_id}`.
@router.get("/facets", response_model=FacetsResponse, responses=_ERRORS)
def deposit_facets(
    field: FacetField, container: ContainerDep, principal: PrincipalDep
) -> FacetsResponse:
    dto = GetSecurityFacets(deposit_uow(container.get_uow)).execute(field)
    return FacetsResponse(**dto.model_dump())


@router.get("/matches", response_model=MatchesResponse, responses=_ERRORS)
def matches(container: ContainerDep, principal: PrincipalDep) -> MatchesResponse:
    """The rows of each list that have a twin in the other (same borrower, depositor, amount,
    giving date and due date), by reference id. Worked out now; nothing is linked."""
    securities, deposits = GetMatches(container.get_uow).execute()
    return MatchesResponse(securities=securities, deposits=deposits)


@router.get(
    "/export",
    response_class=StreamingResponse,
    responses={
        **_ERRORS,
        200: {
            "description": "A file of the deposits, as an attachment",
            "content": {CSV_TYPE: {"schema": _FILE}, XLSX_TYPE: {"schema": _FILE}},
            "headers": {
                "Content-Disposition": {
                    "schema": {"type": "string"},
                    "description": 'attachment; filename="deposits_export_<time>.<csv|xlsx>"',
                }
            },
        },
    },
)
def export_deposits(
    principal: PrincipalDep,
    container: ContainerDep,
    file_format: Annotated[Literal["csv", "xlsx"], Query(alias="format")] = "csv",
) -> StreamingResponse:
    """Every deposit as a CSV or XLSX file, written by the security export's own writer, with its
    formula guard (CWE-1236)."""
    exported = ExportSecurities(deposit_uow(container.get_uow), "deposits").execute(file_format)
    note(container, DEPOSITS_EXPORTED, principal.user_id)
    return StreamingResponse(
        iter([exported.data]),
        media_type=exported.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{exported.file_name}"',
            "Content-Length": str(len(exported.data)),
        },
    )


@router.post(
    "",
    response_model=SecurityDetail,
    status_code=201,
    responses={
        **_ERRORS,
        503: {"model": Problem, "description": "No free reference id; try again"},
        201: {
            "description": "The new deposit; `ETag` is its version",
            "headers": {
                "ETag": {"schema": {"type": "string"}, "description": 'Its `"v<n>"`'},
                "Location": {"schema": {"type": "string"}, "description": "/api/deposits/{ref}"},
            },
        },
    },
)
def create_deposit(
    principal: BookkeeperDep,
    body: SecurityCreateRequest,
    container: ContainerDep,
    response: Response,
):
    """Record a deposit. The server mints the reference id."""
    try:
        created = CreateSecurity(
            deposit_uow(container.get_uow),
            DepositReferenceIdService(),
            container.event_bus,
            container.clock,
        ).execute(SecurityCreateDTO(**body.model_dump()))
    except ReferenceIdUnavailableError:
        return problem_response(
            503,
            "reference_id_unavailable",
            "No free reference id; try again",
            headers={"Retry-After": "1"},
        )
    response.headers["Location"] = f"/api/deposits/{created.reference_id}"
    return _with_etag(created, response)


@router.get(
    "/{reference_id}",
    response_model=SecurityDetail,
    responses={**_ERRORS, **_NOT_FOUND, **_ETAG_HEADER},
)
def read_deposit(
    reference_id: ReferencePath,
    container: ContainerDep,
    principal: PrincipalDep,
    response: Response,
) -> SecurityDetail:
    dto = GetSecurity(deposit_uow(container.get_uow)).execute(reference_id)
    if dto is None:
        raise HTTPException(status_code=404)
    return _read_back(deposit_uow(container.get_uow), dto, response)


@router.patch(
    "/{reference_id}",
    response_model=SecurityDetail,
    responses={**_WRITE_ERRORS, **_REFUSED},
)
def patch_deposit(
    principal: BookkeeperDep,
    reference_id: ReferencePath,
    body: SecurityPatchRequest,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
):
    """Edit fields of one deposit, with the security edit's rules."""
    factory = deposit_uow(container.get_uow)
    changes = body.model_dump(exclude={"reference_id"}, exclude_none=True)
    try:
        saved = UpdateSecurity(factory, container.clock).execute(
            reference_id, SecurityUpdateDTO(**changes), version, strict=True
        )
    except SecurityWriteRefused as exc:
        return _refused(exc)
    return _read_back(factory, saved, response)


@router.delete(
    "/{reference_id}",
    status_code=204,
    response_class=Response,
    responses={**_WRITE_ERRORS, **_NOT_FOUND},
)
def delete_deposit(
    principal: BookkeeperDep,
    reference_id: ReferencePath,
    version: IfMatchDep,
    container: ContainerDep,
) -> Response:
    """Delete one deposit. Its reference id is not issued again."""
    try:
        DeleteSecurity(deposit_uow(container.get_uow), DepositReferenceIdService).execute(
            reference_id, version, allow_pending=True, refuse_archived=True
        )
    except SecurityWriteRefused as exc:
        return _refused(exc)
    return Response(status_code=204)


@router.post(
    "/extend",
    response_model=PendingApproval,
    status_code=202,
    responses={**_ERRORS, **ACCEPTED_RESPONSES, **_REFUSED},
)
def extend_deposits(principal: BookkeeperDep, body: DepositExtendRequest, container: ContainerDep):
    """Extend one deposit or several: a report waits for approval (202), as for securities.
    Nothing is extended until it is approved. A deposit in a report that already waits is a 409
    `deposit_in_pending_report`, and then no report is made."""
    try:
        report = ProposeBulkExtend(container.get_uow, container.event_bus, container.clock).execute(
            body.reference_ids,
            extension_period=body.extension_period,
            unit=body.extension_period_unit,
            interest_rate=body.interest_rate,
            commission_rate=body.commission_rate,
            tds_flag=body.tds_flag,
            list_name=ReportList.DEPOSITS,
        )
    except SecurityWriteRefused as exc:
        return _refused(exc)
    return accepted_for_approval(report.report_id)


@router.post(
    "/{reference_id}/paid-off",
    response_model=PaidOffResponse,
    status_code=201,
    responses={
        **_ERRORS,
        **_REFUSED,
        201: {
            "description": "A Daily paid-off report now waits for approval",
            "headers": {
                "Location": {"schema": {"type": "string"}, "description": "/api/approvals/{id}"}
            },
        },
    },
)
def mark_deposit_paid_off(
    principal: BookkeeperDep,
    reference_id: ReferencePath,
    body: PaidOffRequest,
    container: ContainerDep,
    response: Response,
) -> PaidOffResponse:
    """A report goes to approval; the deposit is archived only when it is approved."""
    try:
        report = MarkPaidOff(container.get_uow, container.event_bus, container.clock).execute(
            reference_id, PaidOffRequestDTO(**body.model_dump()), ReportList.DEPOSITS
        )
    except SecurityWriteRefused as exc:
        return _refused(exc, loc=["path", "reference_id"])
    response.headers["Location"] = f"/api/approvals/{report.report_id}"
    return PaidOffResponse(report_id=report.report_id)
