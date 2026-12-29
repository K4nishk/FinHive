"""Where the master key is kept (lane KEY; Q212 to Q214).

- `GET /api/key/state`: `open`, or `setup` while the key still has to be given a place outside the
  FinHive folder. No sign-in: the page asks before it shows anything. A locked FinHive (the key is
  not at its saved place) answers from `api/key_gate.py`, which serves no other route.
- `GET  /api/key` (owner): where the key is kept, and who moved it.
- `GET  /api/key/places` (owner): the drives this PC has.
- `POST /api/key/place-check` (owner): whether a typed folder can take the key.
- `POST /api/key/lock` (signed in), `/lock-down` (owner), `/activity` (signed in): Q243, Q245.
- `POST /api/key/move` (owner): the password, two words of the backup just saved, the folder.

A restore from the backup exists only on the locked screen (`api/key_gate.py`).

Not mounted in hosted mode: there the key comes from the environment, as before. No path and no
key goes on a log line or in an error body (rule 9).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from finhive_app.api.deps import ContainerDep, OwnerDep, PrincipalDep
from finhive_app.api.errors import problem_response
from finhive_app.api.models.common import Problem
from finhive_app.api.routers.account import _local, _step_up, _unsupported
from finhive_app.api.routers.auth import MAX_PASSWORD_CHARS
from finhive_app.infrastructure.security import key_custody, key_location, key_log, key_places
from finhive_app.infrastructure.security.key_move import MoveRefused
from finhive_app.infrastructure.security.key_store import FolderKeyStore, KeyStoreError
from finhive_app.infrastructure.security.lock_state import LOCKDOWN, MANUAL
from finhive_app.infrastructure.security.security_log import KEY_MOVED, LOCKED_DOWN, note

router = APIRouter(prefix="/api/key", tags=["key"])
logger = logging.getLogger(__name__)

_MAX_FOLDER_CHARS = 1000

# One sentence per refusal, shared with the locked screen's restore. No path, no key.
MOVE_REFUSALS = {
    "backup_first": (409, "Save a backup of the key first"),
    "words_wrong": (400, "Those are not the words of the backup you saved"),
    "key_not_there": (409, "The key is not at its saved place: plug in your key drive"),
    "same_place": (409, "The key is already in that folder"),
    "key_already_there": (409, "That folder holds another key. Choose an empty folder"),
    "not_saved": (503, "The key could not be saved there, so nothing changed"),
    "not_proven": (503, "The new copy did not open the ledger, so nothing changed"),
    "location_not_saved": (503, "The new place could not be remembered, so nothing changed"),
    "wrong_words": (400, "Those words do not open this backup"),
    "not_a_backup": (400, "That file is not a FinHive key backup"),
    "does_not_open_ledger": (400, "That backup does not open this ledger"),
    "other_key": (400, "That backup is of another key, not the one FinHive was using"),
    "new_copy_lost": (
        503,
        "The key could not be written back after the old copy was removed. Check that you have "
        "your backup file and its 6 words",
    ),
}


def move_refused(code: str) -> JSONResponse:
    status, sentence = MOVE_REFUSALS[code]
    return problem_response(status, code, sentence)


def place_refused(refused: key_location.PlaceRefused) -> JSONResponse:
    return problem_response(400, refused.code, refused.sentence)


class KeyStateResponse(BaseModel):
    state: Literal["open", "setup", "locked"] = Field(
        description="`setup`: the owner must give the key a place before FinHive is used. "
        "`locked`: the key is not at its saved place, and no data is open"
    )
    reason: (
        Literal[
            "missing", "damaged", "location_unreadable", "unprotected", "wrong_key", "start_failed"
        ]
        | None
    ) = Field(default=None, description="Why it is locked")
    saved_place: str | None = Field(
        default=None, description="Only while locked: the folder FinHive looked in"
    )
    locked_by: Literal["idle", "manual", "lockdown"] | None = Field(
        default=None, description="Locked by time, a person or the owner's Lock down (Q243, Q245)"
    )
    key_there: bool | None = Field(
        default=None, description="With `locked_by`: is the key at its saved place now?"
    )
    needs_sign_in: bool = Field(
        default=False, description="With `locked_by`: opening now ends every session"
    )
    replug_opens: bool = Field(
        default=False,
        description="With `locked_by`: the key drive, taken out and put back, opens it with no "
        "password",
    )
    can_lock: bool = Field(default=False, description="Open, and the key can be read again")
    idle_minutes: int = Field(default=15, description="With `can_lock`: locks after this time")


def open_state(gate) -> KeyStateResponse:
    if gate is not None and gate.setup_required():
        return KeyStateResponse(state="setup")
    return KeyStateResponse(state="open", can_lock=gate is not None and gate.can_lock())


class KeyMoveEntry(BaseModel):
    at: datetime
    user_number: int | None = Field(description="Null: done with nobody signed in")
    action: Literal["set", "moved", "restored"]


class KeyPlaceStatus(BaseModel):
    setup_required: bool
    movable: bool = Field(description="False when the key comes from `.env` or a server ledger")
    saved_place: str | None
    keeps_access_rules: bool | None = Field(
        description="False: the drive cannot limit who reads the key (exFAT, most pendrives)"
    )
    old_copy_left: bool = Field(description="A copy of the key is still in the data folder")
    new_key_advised: bool = Field(
        description="The key left FinHive's folder and was not replaced since, so a copy of it "
        "may remain on this PC (Q249)"
    )
    moves: list[KeyMoveEntry]


class KeyPlace(BaseModel):
    folder: str
    label: str
    kind: Literal["removable", "drive", "network", "pc"]
    keeps_access_rules: bool


class KeyPlaces(BaseModel):
    places: list[KeyPlace]


class PlaceCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder: str = Field(min_length=1, max_length=_MAX_FOLDER_CHARS)


class PlaceCheckResponse(BaseModel):
    folder: str = Field(description="The folder as FinHive would save it")
    keeps_access_rules: bool
    taken: bool = Field(description="It holds another key, which FinHive will not replace")


class MoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(
        min_length=1, max_length=MAX_PASSWORD_CHARS, description="The owner's own password"
    )
    folder: str = Field(min_length=1, max_length=_MAX_FOLDER_CHARS)
    words: list[str] = Field(
        min_length=2, max_length=2, description="Words 2 and 5 of the backup just saved"
    )


class MoveResponse(BaseModel):
    saved_place: str
    keeps_access_rules: bool
    old_copy_left: bool
    offer_rotation: bool = Field(
        description="The key was in FinHive's own folder until now, so a copy may remain on this "
        "PC: offer `POST /api/account/key/rotate` once (Q228)"
    )


_OWNER = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Only the owner can do this"},
}
_REFUSED = {
    400: {"model": Problem, "description": "The folder or the words are refused"},
    409: {"model": Problem, "description": "Not possible as things are"},
    503: {"model": Problem, "description": "It failed, and nothing changed"},
}


def gate_of(request: Request):
    """The running service's key gate (`web_service`); None for an app that has no gate."""
    return getattr(request.app.state, "key_gate", None)


@router.get("/state", response_model=KeyStateResponse, summary="Is the key in place?")
def read_state(request: Request) -> KeyStateResponse:
    gate = gate_of(request)
    return open_state(gate)


def _cannot_lock() -> JSONResponse:
    return problem_response(409, "cannot_lock", "FinHive can lock once its key has a place")


_LOCKS = {409: {"model": Problem, "description": "The key has no place of its own"}}


@router.post("/activity", status_code=204, responses={401: _OWNER[401]})
async def note_activity(request: Request, principal: PrincipalDep) -> Response:
    """The page saw a key press or a pointer: the 15 idle minutes start again (Q243)."""
    gate = gate_of(request)
    if gate is not None:
        gate.active()
    return Response(status_code=204)


@router.post("/lock", status_code=204, responses={401: _OWNER[401], **_LOCKS})
async def lock_now(request: Request, principal: PrincipalDep) -> Response:
    """The Lock button, for everybody signed in: FinHive forgets the key (Q243)."""
    gate = gate_of(request)
    if gate is None or not gate.can_lock() or not gate.lock(MANUAL):
        return _cannot_lock()
    return Response(status_code=204)


@router.post("/lock-down", status_code=204, responses={**_OWNER, **_LOCKS})
async def lock_down(request: Request, principal: OwnerDep, container: ContainerDep) -> Response:
    """The owner thinks somebody got in (Q245): end every session, then forget the key. Opening
    again always needs a sign-in."""
    gate = gate_of(request)
    if gate is None or not gate.can_lock():
        return _cannot_lock()
    try:
        await asyncio.to_thread(container.identity_provider().rotate_signing_key)
    except Exception as exc:  # noqa: BLE001 - it locks all the same; opening ends the sessions
        logger.error("lock down: the sessions were not ended yet (%s)", type(exc).__name__)
    await asyncio.to_thread(note, container, LOCKED_DOWN, principal.user_id)
    gate.lock(LOCKDOWN)
    return Response(status_code=204)


@router.get("", response_model=KeyPlaceStatus, responses=_OWNER, summary="Where the key is kept")
def read_place(principal: OwnerDep) -> KeyPlaceStatus:
    import os

    from finhive_app import config
    from finhive_app.infrastructure.security import key_rotation
    from finhive_app.infrastructure.security.key_provider import key_source

    saved = key_custody.saved_place()
    keeps = None if saved is None else FolderKeyStore(saved).describe().keeps_access_rules
    return KeyPlaceStatus(
        setup_required=key_custody.setup_required(),
        movable=key_source(os.environ) == "file" and not config.database_url_setting(os.environ),
        saved_place=saved,
        keeps_access_rules=keeps,
        old_copy_left=saved is not None and config.KEY_FILE.exists(),
        new_key_advised=saved is not None and key_rotation.new_key_advised(config.KEY_FILE),
        moves=[KeyMoveEntry(**asdict(m)) for m in key_log.read(config.KEY_FILE.parent)],
    )


@router.get("/places", response_model=KeyPlaces, responses=_OWNER, summary="Drives for the key")
def read_places(principal: OwnerDep) -> KeyPlaces:
    return KeyPlaces(places=[KeyPlace(**asdict(p)) for p in key_places.list_places()])


@router.post(
    "/place-check",
    response_model=PlaceCheckResponse,
    responses={**_OWNER, **_REFUSED},
    summary="Can this folder take the key?",
)
def check_place(
    body: PlaceCheckRequest, principal: OwnerDep, container: ContainerDep
) -> PlaceCheckResponse | JSONResponse:
    try:
        folder = key_location.check_new_place(body.folder)
    except key_location.PlaceRefused as refused:
        return place_refused(refused)
    store = FolderKeyStore(folder)
    try:
        taken = False
        if store.exists():
            try:
                held = container.key_store().read()
                taken = not key_custody._covers(held, store.read())
            except KeyStoreError:
                taken = True
        keeps = store.describe().keeps_access_rules
    except OSError:  # a folder this account may not read: no path in the answer or the log
        return move_refused("not_saved")
    return PlaceCheckResponse(folder=folder, keeps_access_rules=keeps, taken=taken)


@router.post(
    "/move",
    response_model=MoveResponse,
    responses={**_OWNER, **_REFUSED},
    summary="Move the key to another place",
)
def move_key(
    body: MoveRequest, request: Request, principal: OwnerDep, container: ContainerDep
) -> MoveResponse | JSONResponse:
    from finhive_app.infrastructure.security.key_rotation import RotationRefused

    provider = _local(container)
    if provider is None:
        return _unsupported()
    refusal = _step_up(
        request,
        principal,
        provider,
        body.current_password,
        "key move refused for user %d: wrong password",
    )
    if refusal is not None:
        return refusal
    try:
        outcome = container.move_key(
            principal.user_id,
            body.folder,
            body.words,
            provider.user_number(principal.user_id),
        )
    except key_location.PlaceRefused as refused:
        return place_refused(refused)
    except MoveRefused as refused:
        logger.warning("key move refused (%s)", refused.code)
        return move_refused(refused.code)
    except RotationRefused:
        return problem_response(
            409, "key_not_movable", "This key is not kept by FinHive, so it cannot be moved here"
        )
    note(container, KEY_MOVED, principal.user_id)
    saved = key_custody.saved_place() or ""
    return MoveResponse(
        saved_place=saved,
        keeps_access_rules=FolderKeyStore(saved).describe().keeps_access_rules,
        old_copy_left=outcome.old_copy_left,
        offer_rotation=outcome.left_finhive,
    )
