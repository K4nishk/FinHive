"""The security record and the AI service's key, for the owner (Q246, Q247).

- `GET /api/security/activity`: sign-ins, failed passwords, exports, full PANs shown, key changes.
- `GET /api/security/ask-key`: where the key of the AI service is. Never the key.
- `PUT` and `DELETE /api/security/ask-key`: save or remove it, encrypted in the ledger.

In hosted mode the AI service's key is the server's own secret, so these two answer 409 there.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from finhive_app import config
from finhive_app.api.deps import ContainerDep, OwnerDep
from finhive_app.api.errors import problem_response
from finhive_app.api.models.common import Problem
from finhive_app.infrastructure.security.security_log import ASK_KEY_CHANGED, note

router = APIRouter(prefix="/api/security", tags=["security"])
logger = logging.getLogger(__name__)

_OWNER: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Only the owner can do this"},
}
_HOSTED = {409: {"model": Problem, "description": "The server keeps this key itself"}}

Action = Literal[
    "signed_in", "sign_in_failed", "sign_in_blocked", "securities_exported", "deposits_exported",
    "pan_shown", "password_changed", "team_changed", "key_backup", "key_moved", "key_replaced",
    "ask_key_changed", "locked_down",
]


class ActivityItem(BaseModel):
    at: datetime
    action: Action
    user_number: int | None = Field(description="Null: nobody that FinHive knows")
    by_you: bool


class ActivityResponse(BaseModel):
    items: list[ActivityItem] = Field(description="Newest first, 200 at most")
    since: datetime | None = Field(description="Your sign-in before this one")
    to_check: int = Field(
        description="Failed sign-ins, and what other people did, since that sign-in"
    )


class AskKeyStatus(BaseModel):
    kept_in: Literal["finhive", "env_file"] | None = Field(description="Null: no key is set")
    in_env_file: bool = Field(description="A key is also in `.env`, in plain text")


class AskKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    api_key: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=16, max_length=300, pattern=r"^[\x21-\x7e]+$"
        ),
    ] = Field(repr=False)


@router.get("/activity", response_model=ActivityResponse, responses=_OWNER)
def read_activity(principal: OwnerDep, container: ContainerDep) -> ActivityResponse:
    record = container.security_log().read(principal.user_id)
    number_of = getattr(container.identity_provider(), "user_number", lambda _id: None)
    numbers = {e.user_id: number_of(e.user_id) for e in record.events if e.user_id}
    return ActivityResponse(
        items=[
            ActivityItem(
                at=e.at,
                action=e.action,  # type: ignore[arg-type]
                user_number=numbers.get(e.user_id) if e.user_id else None,
                by_you=e.user_id == principal.user_id,
            )
            for e in record.events
        ],
        since=record.since,
        to_check=record.to_check,
    )


def _kept_by_the_server() -> JSONResponse:
    return problem_response(409, "kept_by_the_server", "The server keeps this key itself")


@router.get("/ask-key", response_model=AskKeyStatus, responses={**_OWNER, **_HOSTED})
def read_ask_key(principal: OwnerDep, container: ContainerDep) -> AskKeyStatus | JSONResponse:
    if config.hosted_mode():
        return _kept_by_the_server()
    name = container.ask_key_name()
    in_env = bool(os.environ.get(name, "").strip())
    stored = container.app_secrets().get(name) is not None
    return AskKeyStatus(
        kept_in="finhive" if stored else "env_file" if in_env else None, in_env_file=in_env
    )


@router.put("/ask-key", status_code=204, responses={**_OWNER, **_HOSTED})
def save_ask_key(body: AskKeyRequest, principal: OwnerDep, container: ContainerDep) -> Response:
    if config.hosted_mode():
        return _kept_by_the_server()
    container.app_secrets().put(container.ask_key_name(), body.api_key)
    note(container, ASK_KEY_CHANGED, principal.user_id)
    return Response(status_code=204)


@router.delete("/ask-key", status_code=204, responses={**_OWNER, **_HOSTED})
def remove_ask_key(principal: OwnerDep, container: ContainerDep) -> Response:
    if config.hosted_mode():
        return _kept_by_the_server()
    if container.app_secrets().remove(container.ask_key_name()):
        note(container, ASK_KEY_CHANGED, principal.user_id)
    return Response(status_code=204)
