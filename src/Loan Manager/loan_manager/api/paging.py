"""Opaque cursors for keyset paging (KCH-120, API_CONVENTIONS rule 15).

A list route returns `Page[T]` with `next_cursor`. The cursor says where the next page starts,
as the key of the last row returned (a reference id, a row id), never as a name or an amount:
a cursor travels in a URL, and URLs reach logs.

A cursor is signed, and the signature covers WHO and WHAT it was made for: the caller's
organisation and user, the route template (`/api/securities`), and the values of the list's filter
and sort parameters. A cursor replayed by another user, another organisation, on another
endpoint, or with another filter is refused with `400 invalid_cursor`. A cursor never carries
anything that grants access: the route still checks the principal and applies the filters on
every request.

A router never builds the binding by hand. It takes `CursorsDep`, which is already bound to the
signed-in principal and the matched route::

    from loan_manager.api.deps import CursorsDep, PrincipalDep
    from loan_manager.api.models.common import Page

    @router.get("", response_model=Page[SecuritySummary])
    def list_securities(cursors: CursorsDep, principal: PrincipalDep, status: str | None = None,
                   sort: str = "reference", cursor: str | None = None,
                   limit: Annotated[int, Query(ge=1, le=100)] = 50):
        after = cursors.decode(cursor, status=status, sort=sort)   # None on page one
        rows = use_case.execute(after=after and after["ref"], limit=limit + 1, ...)
        more = len(rows) > limit
        rows = rows[:limit]
        last = {"ref": rows[-1].ref}
        next_cursor = cursors.encode(last, status=status, sort=sort) if more else None
        return Page(items=[...], next_cursor=next_cursor)

Pass EVERY parameter that changes which rows come back or in what order (filters, sort, include
flags) to both calls, the same names and values. `decode` raises `InvalidCursorError`, which
`errors.install_error_handlers` turns into the 400 body; a route never catches it.

Lists sorted in the app by an encrypted column (ARB design decision 05) page by reference id or
by offset, never by the sort value: the position is readable, and a name or an amount in it
would sit in a URL.

The signing key is made fresh for each process (nothing is read from disk), so a cursor from
before a restart is refused and the client starts again from page one. Hosted-phase debt: see
`docs/API_CONVENTIONS.md`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping

from loan_manager.api.errors import InvalidCursorError
from loan_manager.application.interfaces.identity import Principal

CursorValue = str | int | bool | None

MAX_CURSOR_CHARS = 512
MIN_KEY_BYTES = 32
_VERSION = "c1"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    """Strict: only the URL-safe alphabet, and only the one spelling `_b64` writes, so a
    cursor re-spelled in another base64 form (`+` and `/`, padding) is refused."""
    if not text or not text.isascii():
        raise InvalidCursorError
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise InvalidCursorError from exc
    if _b64(raw) != text:
        raise InvalidCursorError
    return raw


class CursorCodec:
    def __init__(self, key: bytes | None = None) -> None:
        """`key` is for tests; by default a fresh random key. A key shorter than 32 bytes
        (an empty one most of all) is refused: HMAC with it would sign nothing."""
        if key is None:
            key = secrets.token_bytes(MIN_KEY_BYTES)
        if len(key) < MIN_KEY_BYTES:
            raise ValueError(f"the cursor key needs at least {MIN_KEY_BYTES} bytes")
        self._key = key

    def _mac(self, scope: str, payload: bytes) -> bytes:
        message = scope.encode("utf-8") + b"\x00" + _VERSION.encode("ascii") + b"\x00" + payload
        return hmac.new(self._key, message, hashlib.sha256).digest()

    def encode(self, scope: str, position: Mapping[str, CursorValue]) -> str:
        """The cursor for a page that starts after `position`. Programming errors raise
        (a non-scalar value, an oversized cursor); they are never a client's fault."""
        for key, value in position.items():
            if not isinstance(key, str) or not isinstance(value, (str, int, bool, type(None))):
                raise TypeError("a cursor position holds scalar values under string keys")
        payload = json.dumps(dict(position), separators=(",", ":"), sort_keys=True).encode("utf-8")
        token = f"{_VERSION}.{_b64(payload)}.{_b64(self._mac(scope, payload))}"
        if len(token) > MAX_CURSOR_CHARS:
            raise ValueError("a cursor position must stay small: keep a key, not a record")
        return token

    def decode(self, scope: str, token: str | None) -> dict[str, CursorValue] | None:
        """The position inside `token`, or None for no cursor (page one).
        Raises `InvalidCursorError` for anything that this codec did not make for `scope`."""
        if token is None:
            return None
        if len(token) > MAX_CURSOR_CHARS:
            raise InvalidCursorError
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != _VERSION:
            raise InvalidCursorError
        payload, signature = _unb64(parts[1]), _unb64(parts[2])
        if not hmac.compare_digest(signature, self._mac(scope, payload)):
            raise InvalidCursorError
        try:
            position = json.loads(payload)
        except ValueError as exc:  # signed by us, so only a bug can land here
            raise InvalidCursorError from exc
        if not isinstance(position, dict):
            raise InvalidCursorError
        return position


class RequestCursors:
    """The codec bound to one request: the signed-in principal and the matched route. Get it
    from `CursorsDep`. The binding is built here, so a router cannot forget a part of it."""

    def __init__(self, codec: CursorCodec, principal: Principal, route: str) -> None:
        self._codec = codec
        self._principal = principal
        self._route = route

    def _binding(self, filters: Mapping[str, object]) -> str:
        try:
            return json.dumps(
                {
                    "org": self._principal.org_id,
                    "user": self._principal.user_id,
                    "route": self._route,
                    "filters": filters,
                },
                separators=(",", ":"),
                sort_keys=True,
            )
        except TypeError as exc:  # a filter value that is not plain JSON: a bug in the router
            raise TypeError("a cursor filter holds strings, numbers, booleans and None") from exc

    def encode(self, position: Mapping[str, CursorValue], **filters: object) -> str:
        return self._codec.encode(self._binding(filters), position)

    def decode(self, token: str | None, **filters: object) -> dict[str, CursorValue] | None:
        return self._codec.decode(self._binding(filters), token)
