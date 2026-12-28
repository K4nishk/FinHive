"""GET and PUT /api/me/preferences: the signed-in person's theme and status colours
(wave 3, lane W-P; API-12, R9; decisions Q8 and Q43).

Every role reads and writes only its OWN row: the key is the principal's `user_id`, never a
path or body value, so there is no way to name another person's. A person with no row reads
the defaults the desktop uses today, at version 0. `PUT` replaces the whole row and takes
`If-Match: "v<n>"`: `"v0"` creates the first row, and a stale tag is 409 `edit_conflict`.
"""

from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from finhive_app.api.concurrency import WRITE_ERRORS, IfMatchDep, etag_for
from finhive_app.api.deps import ContainerDep, PrincipalDep
from finhive_app.api.models.common import Problem
from finhive_app.application.interfaces.preferences_store import UserPreferences
from finhive_app.application.use_cases.preferences.preferences import (
    GetMyPreferences,
    ReplaceMyPreferences,
)
from finhive_app.domain.value_objects.status import SecurityStatus

router = APIRouter(prefix="/api/me/preferences", tags=["preferences"])

_HEX_COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")


class StatusColour(BaseModel):
    """The shape the desktop's `custom_colours` uses: `#rrggbb` only, no names or `rgb()`."""

    model_config = ConfigDict(extra="forbid")

    background: str
    text: str
    bold: bool = True

    @field_validator("background", "text")
    @classmethod
    def _hex(cls, value: str) -> str:
        if not _HEX_COLOUR.match(value):
            raise ValueError("must be a colour like #1a2b3c")
        return value.lower()


class StatusColours(BaseModel):
    """One optional colour for each security status, under the status's own name ("Active").
    A fixed set of keys, not a free-form object: a client cannot invent one. A status left out
    uses the theme's own colour."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    active: StatusColour | None = Field(default=None, alias=SecurityStatus.ACTIVE.value)
    overdue: StatusColour | None = Field(default=None, alias=SecurityStatus.OVERDUE.value)
    pending: StatusColour | None = Field(default=None, alias=SecurityStatus.PENDING.value)
    paidoff: StatusColour | None = Field(default=None, alias=SecurityStatus.PAIDOFF.value)

    def to_stored(self) -> dict[str, dict]:
        """`{"Overdue": {...}}` for the statuses that were set, as the desktop keeps them."""
        return {
            alias: getattr(self, name).model_dump()
            for name, alias in (
                ("active", SecurityStatus.ACTIVE.value),
                ("overdue", SecurityStatus.OVERDUE.value),
                ("pending", SecurityStatus.PENDING.value),
                ("paidoff", SecurityStatus.PAIDOFF.value),
            )
            if getattr(self, name) is not None
        }


TextSize = Literal["small", "normal", "large", "largest"]


class PreferencesBody(BaseModel):
    """The whole preference row."""

    model_config = ConfigDict(extra="forbid")

    theme: Literal["dark", "light"] | None = Field(description="Null: follow the system")
    status_colours: StatusColours = Field(default_factory=StatusColours)
    value_size: TextSize | None = Field(default=None, description="Left out: normal")
    heading_size: TextSize | None = Field(default=None, description="Left out: normal")


class PreferencesResponse(PreferencesBody):
    theme: Literal["dark", "light"] | None = Field(
        default=None, description="Left out: follow the system"
    )
    row_version: int = Field(description="0 until the person has saved once")

    @classmethod
    def from_entity(cls, prefs: UserPreferences) -> PreferencesResponse:
        return cls(
            theme=prefs.theme,  # type: ignore[arg-type]
            status_colours=StatusColours.model_validate(prefs.status_colours),
            value_size=prefs.value_size,  # type: ignore[arg-type]
            heading_size=prefs.heading_size,  # type: ignore[arg-type]
            row_version=prefs.row_version,
        )


_AUTH_ERRORS: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Not signed in"},
}


@router.get(
    "", response_model=PreferencesResponse, response_model_exclude_none=True, responses=_AUTH_ERRORS
)
def read_my_preferences(
    principal: PrincipalDep, container: ContainerDep, response: Response
) -> PreferencesResponse:
    prefs = GetMyPreferences(container.preferences_store()).execute(principal.user_id)
    response.headers["ETag"] = etag_for(prefs.row_version)
    return PreferencesResponse.from_entity(prefs)


@router.put(
    "",
    response_model=PreferencesResponse,
    response_model_exclude_none=True,
    responses={**_AUTH_ERRORS, **WRITE_ERRORS},
)
def replace_my_preferences(
    principal: PrincipalDep,  # first: a caller who is not signed in is 401, never 428
    version: IfMatchDep,
    body: PreferencesBody,
    container: ContainerDep,
    response: Response,
) -> PreferencesResponse:
    saved = ReplaceMyPreferences(container.preferences_store()).execute(
        principal.user_id,
        body.theme,
        body.status_colours.to_stored(),
        version,
        value_size=body.value_size,
        heading_size=body.heading_size,
    )
    response.headers["ETag"] = etag_for(saved.row_version)
    return PreferencesResponse.from_entity(saved)


__all__ = ["router"]
