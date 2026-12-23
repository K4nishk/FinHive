"""The Deposits list (wave 5, lane DEPOSITS, Q209): the same rows as the securities, kept apart.

Every route runs the security routes' own use cases on the Deposits unit of work
(`application/deposit_list.py`), so the rules, roles (every role reads, the owner and the
bookkeeper write), `If-Match`, bounds and refusals are those of `/api/securities`. No route here can
reach a security. Not here yet: bulk actions, paid off, reports and approvals.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Response
from fastapi.responses import StreamingResponse

from loan_manager.api.concurrency import WRITE_ERRORS, IfMatchDep
from loan_manager.api.deps import BookkeeperDep, ContainerDep, CursorsDep, PrincipalDep
from loan_manager.api.errors import problem_response
from loan_manager.api.models.common import Page, Problem
from loan_manager.api.models.securities import (
    DepositExtendRequest,
    FacetsResponse,
    MatchesResponse,
    SecurityCreateRequest,
    SecurityDetail,
    SecurityPatchRequest,
    SecuritySummary,
)
from loan_manager.api.routers.securities import (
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
from loan_manager.application.deposit_list import deposit_uow
from loan_manager.application.dtos.security_dto import (
    ExtendSecurityDTO,
    SecurityCreateDTO,
    SecurityFilterDTO,
    SecurityUpdateDTO,
)
from loan_manager.application.dtos.security_read_dto import FacetField, SortField
from loan_manager.application.security_errors import SecurityWriteRefused
from loan_manager.application.use_cases.data.export_securities import (
    CSV_TYPE,
    XLSX_TYPE,
    ExportSecurities,
)
from loan_manager.application.use_cases.securities.create_security import CreateSecurity
from loan_manager.application.use_cases.securities.delete_security import DeleteSecurity
from loan_manager.application.use_cases.securities.extend_security import ExtendSecurity
from loan_manager.application.use_cases.securities.get_matches import GetMatches
from loan_manager.application.use_cases.securities.get_security import GetSecurity
from loan_manager.application.use_cases.securities.get_security_facets import GetSecurityFacets
from loan_manager.application.use_cases.securities.update_security import UpdateSecurity
from loan_manager.domain.errors import ReferenceIdUnavailableError
from loan_manager.domain.services.reference_id_service import DepositReferenceIdService
from loan_manager.domain.value_objects.status import SecurityStatus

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
    "/{reference_id}/extend",
    response_model=SecurityDetail,
    responses={**_WRITE_ERRORS, **_REFUSED},
)
def extend_deposit(
    principal: BookkeeperDep,
    reference_id: ReferencePath,
    body: DepositExtendRequest,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
):
    """Extend one deposit, at once: the new giving date is the old due date."""
    factory = deposit_uow(container.get_uow)
    try:
        saved = ExtendSecurity(factory, container.event_bus, container.clock).execute(
            reference_id, ExtendSecurityDTO(**body.model_dump()), version, strict=True
        )
    except SecurityWriteRefused as exc:
        return _refused(exc)
    return _read_back(factory, saved, response)
