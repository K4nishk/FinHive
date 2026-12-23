"""Autocomplete lists (wave 2b, lane R1; API-01). The whole list for a field comes back and the
client narrows it as the user types: no typed fragment ever goes into a URL (decision Q36)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from loan_manager.api.deps import ContainerDep, PrincipalDep
from loan_manager.api.models.common import Problem
from loan_manager.api.models.securities import LookupEntry, LookupResponse
from loan_manager.application.dtos.security_read_dto import LOOKUP_FIELDS
from loan_manager.application.use_cases.securities.get_lookup_entries import GetLookupEntries

router = APIRouter(prefix="/api/lookups", tags=["lookups"])


@router.get(
    "/{field}",
    response_model=LookupResponse,
    responses={
        401: {"model": Problem, "description": "Not signed in"},
        403: {"model": Problem, "description": "No access to this organisation"},
        404: {"model": Problem, "description": "Not a lookup field"},
    },
)
def read_lookup(
    field: str, container: ContainerDep, principal: PrincipalDep, active_only: bool = True
) -> LookupResponse:
    if field not in LOOKUP_FIELDS:  # an allow-list: the repository would answer for any column
        raise HTTPException(status_code=404)
    entries = GetLookupEntries(container.get_uow).execute(field, active_only=active_only)
    return LookupResponse(field=field, values=[LookupEntry(**e.model_dump()) for e in entries])
