"""If-Match and ETag for the write routes (wave 3, lane W0; KCH-121, decision Q43).

A row's version is its `row_version` integer. The ETag is `"v<n>"`, a strong validator with
the quotes. A write route takes the client's version from `If-Match` with `IfMatchDep` and
hands it to a use case; a use case that finds the stored version moved on raises
`StaleVersionError`, which `errors.py` answers as 409 `edit_conflict` with `current_version`
and no row data.

- no `If-Match` header: 428 `if_match_required`
- a header that is not exactly `"v<n>"` (weak `W/`, a list, `*`, no quotes, a sign): 428 too,
  because a malformed token is as good as none and must never be guessed at
- a stale version: 409 `edit_conflict`
"""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import Depends, Header, HTTPException

from loan_manager.api.models.common import Problem

# At most nine digits: a version is a count of edits, and a longer number is not one.
_STRONG_TAG = re.compile(r'^"v([0-9]{1,9})"$')


def etag_for(version: int) -> str:
    """The ETag for a row at `version`: `"v3"` (with the quotes)."""
    return f'"v{version}"'


def require_if_match(header: str | None) -> int:
    """The version an `If-Match` header names. Raises 428 when it is missing or malformed."""
    match = _STRONG_TAG.match(header.strip()) if header else None
    if match is None:
        # The 428 handler in errors.py gives the code `if_match_required` and a fixed title;
        # the header's own text is never echoed.
        raise HTTPException(status_code=428)
    return int(match.group(1))


def _if_match_version(
    if_match: Annotated[str | None, Header(description='The row version, as `"v<n>"`')] = None,
) -> int:
    return require_if_match(if_match)


IfMatchDep = Annotated[int, Depends(_if_match_version)]
"""Route parameter: the version the client read, from `If-Match`."""


# `responses=` entries for a write route that takes If-Match, so the snapshot documents both.
WRITE_ERRORS: dict[int | str, dict] = {
    409: {
        "model": Problem,
        "description": "The record changed since it was read; `current_version` says to what",
    },
    428: {"model": Problem, "description": "If-Match is missing or not a version tag"},
}
