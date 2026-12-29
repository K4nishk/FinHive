"""People and their PANs (wave 5; Q215 to Q217, Q221).

Everybody signed in may list the people: a PAN is always masked there. Only the owner imports,
changes or removes one; a bookkeeper may also add (Q226) and show one (Q237). A PAN leaves the
server in one answer only, `POST .../reveal`, which records who asked before it answers (and is
`no-store`, as every API answer is). No PAN is in a URL, a log line, an error body, an export, a
report or anything Ask FinHive can read.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from finhive_app.api.concurrency import IfMatchDep
from finhive_app.api.deps import BookkeeperDep, ContainerDep, OwnerDep, PrincipalDep
from finhive_app.api.errors import problem_response
from finhive_app.api.import_store import PREVIEW_TTL_SECONDS, GuardedReader, StoreFull
from finhive_app.api.models.common import FieldProblem, Problem
from finhive_app.api.routers.imports import ImportIdPath, _BadUpload, _file_part, _upload_refusal
from finhive_app.api.routers.reports import role_lookup
from finhive_app.application.errors import LedgerBusyError
from finhive_app.application.interfaces.identity import Role
from finhive_app.application.use_cases.people.import_pans import (
    ImportPans,
    PanFileUnreadable,
    PanImportRefused,
    PanRow,
    PanSort,
)
from finhive_app.application.use_cases.people.pans import (
    AddPerson,
    ListPanEvents,
    ListPeople,
    PanRefused,
    RemovePan,
    RevealPan,
    SavePan,
)
from finhive_app.infrastructure.csv.pan_sheet import PanSheetReader
from finhive_app.infrastructure.security.security_log import PAN_SHOWN, note

router = APIRouter(prefix="/api/people", tags=["people"])

MAX_ACCEPTED = 10_000
_AUTH = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Only the owner may do this"},
}
_AUTH_SHOW = {**_AUTH, 403: {"model": Problem, "description": "A viewer may not do this"}}
_NOT_FOUND = {404: {"model": Problem, "description": "No such person"}}
_STALE = {
    409: {
        "model": Problem,
        "description": (
            "The PAN changed since it was read (`edit_conflict`), or another person has the same "
            "PAN (`pan_used_by_other`: send `allow_shared` to save it anyway)"
        ),
    }
}
PersonId = Annotated[int, Path(ge=1, le=2_147_483_647)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PersonResponse(BaseModel):
    name: str
    roles: list[Literal["borrower", "depositor"]]
    lists: list[Literal["securities", "deposits"]]
    person_id: int | None = Field(description="Set when a PAN is held")
    pan_masked: str | None
    row_version: int | None


class PeopleResponse(BaseModel):
    items: list[PersonResponse]


class PanSaveRequest(Strict):
    name: str = Field(min_length=1, max_length=200)
    pan: str = Field(min_length=1, max_length=20)
    # The version the owner saw; left out (or null) when they saw no PAN.
    row_version: int | None = Field(default=None, ge=1)
    allow_shared: bool = False


class PanSaved(BaseModel):
    person_id: int
    row_version: int


class PersonAddRequest(Strict):
    name: str = Field(min_length=1, max_length=200)
    pan: str = Field(min_length=1, max_length=20)
    accept_close: bool = False
    allow_shared: bool = False


class PersonAddedResponse(BaseModel):
    person_id: int | None = Field(description="Null when nothing was saved")
    close_name: str | None = Field(
        description="A name already there that is close: send `accept_close` to add anyway"
    )


class PanRevealed(BaseModel):
    pan: str


class PanEventResponse(BaseModel):
    at: datetime
    name: str | None = Field(description="Null only for an old record of a PAN that was removed")
    action: Literal["added", "changed", "revealed", "removed"]
    by_role: Role | None = Field(
        description="The role that person has now; null when they have none"
    )


class PanEventsResponse(BaseModel):
    items: list[PanEventResponse]


HeldReason = Literal[
    "wrong_format",
    "near_name",
    "differs_from_saved",
    "two_pans_for_one_name",
    "pan_used_by_other",
]


class PanRowResponse(BaseModel):
    line: int
    party: str
    person: str
    pan_masked: str | None = Field(description="Null when the text is not a PAN")
    reasons: list[HeldReason]
    saved_masked: str | None = Field(description="The saved PAN this row would replace")
    can_accept: bool


class PanImportPreview(BaseModel):
    import_id: str
    expires_in: int
    ready: list[PanRowResponse]
    held: list[PanRowResponse]
    not_found: list[str] = Field(description="Names in neither list. Their PANs are not kept")
    already_saved: int
    no_name: int


class PanImportCommit(Strict):
    accepted_lines: list[Annotated[int, Field(ge=1)]] = Field(
        default_factory=list, max_length=MAX_ACCEPTED
    )


class PanImportDone(BaseModel):
    added: int
    changed: int
    left_out: int


def _refused(exc: PanRefused) -> Response:
    if exc.code == "owner_only":
        return problem_response(403, "forbidden", "Only the owner may do this")
    if exc.code == "person_exists":
        return problem_response(409, exc.code, "This person is already in the list")
    if exc.code == "person_not_found":
        return problem_response(404, "not_found", "Not found")
    if exc.code == "pan_used_by_other":
        return problem_response(409, exc.code, "Another person has the same PAN")
    return problem_response(
        422,
        "validation_failed",
        "The request is not valid",
        errors=[
            FieldProblem(
                loc=["body", "name" if exc.code == "name_required" else "pan"], code=exc.code
            )
        ],
    )


@router.get("", response_model=PeopleResponse, responses={401: _AUTH[401]})
def list_people(principal: PrincipalDep, container: ContainerDep) -> PeopleResponse:
    """Every borrower and depositor of both lists, once each, with the PAN masked."""
    people = ListPeople(container.get_uow).execute()
    return PeopleResponse(items=[PersonResponse(**asdict(p)) for p in people])


@router.post(
    "",
    response_model=PersonAddedResponse,
    responses={
        401: _AUTH[401],
        403: {"model": Problem, "description": "A viewer, or a bookkeeper with `allow_shared`"},
        409: {"model": Problem, "description": "`person_exists` or `pan_used_by_other`"},
    },
)
def add_person(body: PersonAddRequest, principal: BookkeeperDep, container: ContainerDep):
    """A new person with their PAN, who may be in neither list (Q226)."""
    if body.allow_shared and principal.role != Role.OWNER:
        return _refused(PanRefused("owner_only"))
    try:
        added = AddPerson(container.get_uow, container.clock).execute(
            body.name,
            body.pan,
            principal.user_id,
            accept_close=body.accept_close,
            allow_shared=body.allow_shared,
        )
    except PanRefused as exc:
        return _refused(exc)
    return PersonAddedResponse(
        person_id=added.saved.id if added.saved else None, close_name=added.close_name
    )


@router.put("/pan", response_model=PanSaved, responses={**_AUTH, **_NOT_FOUND, **_STALE})
def save_pan(body: PanSaveRequest, principal: BookkeeperDep, container: ContainerDep):
    """Add or change one person's PAN; a bookkeeper only adds one to a person with none (Q226).
    The name is in the body, never in a URL (Q36)."""
    try:
        saved = SavePan(container.get_uow, container.clock).execute(
            body.name,
            body.pan,
            body.row_version,
            principal.user_id,
            allow_shared=body.allow_shared,
            add_only=principal.role != Role.OWNER,
        )
    except PanRefused as exc:
        return _refused(exc)
    return PanSaved(person_id=saved.id, row_version=saved.row_version)


@router.post(
    "/{person_id}/pan/reveal",
    response_model=PanRevealed,
    responses={**_AUTH_SHOW, **_NOT_FOUND},
)
def reveal_pan(person_id: PersonId, principal: BookkeeperDep, container: ContainerDep):
    """The full PAN, for the owner or a bookkeeper (Q237). A POST, because it writes: the reveal
    is recorded first."""
    try:
        pan = RevealPan(container.get_uow, container.clock).execute(person_id, principal.user_id)
    except PanRefused as exc:
        return _refused(exc)
    note(container, PAN_SHOWN, principal.user_id)
    return PanRevealed(pan=pan)


@router.delete(
    "/{person_id}/pan",
    status_code=204,
    response_class=Response,
    responses={**_AUTH, **_NOT_FOUND, **_STALE},
)
def remove_pan(
    person_id: PersonId, principal: OwnerDep, version: IfMatchDep, container: ContainerDep
) -> Response:
    """Delete the PAN. The person stays on their list; the record keeps that it was removed."""
    try:
        RemovePan(container.get_uow, container.clock).execute(person_id, version, principal.user_id)
    except PanRefused as exc:
        return _refused(exc)
    return Response(status_code=204)


@router.get("/pan-events", response_model=PanEventsResponse, responses=_AUTH)
def list_pan_events(principal: OwnerDep, container: ContainerDep) -> PanEventsResponse:
    """The last 200 times a PAN was added, changed, revealed or removed, newest first."""
    events = ListPanEvents(container.get_uow).execute()
    role_of = role_lookup(container)
    roles = {user_id: role_of(user_id) for user_id in {e.user_id for e in events}}
    return PanEventsResponse(
        items=[
            PanEventResponse(
                at=e.at.replace(tzinfo=UTC),
                name=e.name,
                action=e.action,
                by_role=roles[e.user_id],
            )
            for e in events
        ]
    )


# ---- the import -----------------------------------------------------------------------------


def _importer(container) -> ImportPans:
    return ImportPans(container.get_uow, GuardedReader(PanSheetReader()), container.clock)


def _row(row: PanRow) -> PanRowResponse:
    return PanRowResponse(
        line=row.line,
        party=row.party,
        person=row.person,
        pan_masked=row.masked,
        reasons=row.reasons,
        saved_masked=row.saved_masked,
        can_accept=row.can_accept,
    )


def _file_refusal(exc: PanFileUnreadable) -> Response:
    return problem_response(
        422,
        "validation_failed",
        "The file cannot be imported",
        errors=[FieldProblem(loc=["body", "file"], code=exc.code.value)],
    )


def _preview(container, principal, store, source) -> PanImportPreview | Response:
    try:
        result: PanSort = _importer(container).preview(source)
    except PanFileUnreadable as exc:
        return _file_refusal(exc)
    try:
        import_id = store.add(principal, source, {"fingerprint": result.fingerprint()}, "pans")
    except StoreFull:
        return problem_response(
            429,
            "too_many_previews",
            "Too many previews are waiting: commit or delete one",
            headers={"Retry-After": "60"},
        )
    return PanImportPreview(
        import_id=import_id,
        expires_in=PREVIEW_TTL_SECONDS,
        ready=[_row(r) for r in result.ready],
        held=[_row(r) for r in result.held],
        not_found=result.not_found,
        already_saved=result.already_saved,
        no_name=result.no_name,
    )


@router.post(
    "/pan-imports",
    status_code=201,
    response_model=PanImportPreview,
    responses={
        **_AUTH,
        413: {"model": Problem, "description": "The request is over 5 MiB"},
        415: {"model": Problem, "description": "The body is not multipart/form-data"},
        422: {"model": Problem, "description": "No usable `file` part, or the file cannot be read"},
        429: {"model": Problem, "description": "Too many previews are waiting"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {
                                "type": "string",
                                "format": "binary",
                                "description": "A .csv or .xlsx file with a Party and a PAN column",
                            }
                        },
                    }
                }
            },
        }
    },
)
async def upload_pans(request: Request, principal: OwnerDep, container: ContainerDep):
    """Say what importing the file would do. Nothing is written; the file waits in memory for 30
    minutes, never on disk."""
    body = await request.body()
    try:
        source = await run_in_threadpool(_file_part, request.headers.get("content-type"), body)
    except _BadUpload as exc:
        return _upload_refusal(exc)
    return await run_in_threadpool(
        _preview, container, principal, request.app.state.pan_import_store, source
    )


@router.post(
    "/pan-imports/{import_id}/commit",
    response_model=PanImportDone,
    responses={
        **_AUTH,
        404: {"model": Problem, "description": "No such preview: not yours, or it has expired"},
        409: {
            "model": Problem,
            "description": "The lists or PANs changed since the preview (`ledger_changed`)",
        },
        422: {
            "model": Problem,
            "description": (
                "An accepted line cannot be saved (`row_cannot_be_accepted`), or two are for one "
                "person (`one_pan_per_person`). The preview is kept"
            ),
        },
    },
)
def commit_pans(
    import_id: ImportIdPath,
    body: PanImportCommit,
    principal: OwnerDep,
    container: ContainerDep,
    request: Request,
):
    """Save the ready rows and the held rows the owner accepted, all or none."""
    store = request.app.state.pan_import_store
    stored = store.take(principal, import_id)
    if stored is None:
        raise HTTPException(status_code=404)
    try:
        done = _importer(container).commit(
            stored.source,
            stored.overwrite_ids["fingerprint"],
            set(body.accepted_lines),
            principal.user_id,
        )
    except LedgerBusyError:
        store.restore(import_id, stored)
        raise
    except PanFileUnreadable as exc:
        return _file_refusal(exc)
    except PanImportRefused as exc:
        if exc.code == "ledger_changed":
            return problem_response(
                409, exc.code, "The people or PANs changed since the preview. Preview again"
            )
        store.restore(import_id, stored)
        return problem_response(
            422,
            "validation_failed",
            "The request is not valid",
            errors=[FieldProblem(loc=["body", "accepted_lines"], code=exc.code)],
        )
    return PanImportDone(**asdict(done))


@router.delete(
    "/pan-imports/{import_id}",
    status_code=204,
    response_class=Response,
    responses={**_AUTH, 404: {"model": Problem, "description": "No such preview"}},
)
def delete_pan_import(import_id: ImportIdPath, principal: OwnerDep, request: Request) -> Response:
    """Throw a preview away. Its file leaves memory at once."""
    if not request.app.state.pan_import_store.discard(principal, import_id):
        raise HTTPException(status_code=404)
    return Response(status_code=204)
