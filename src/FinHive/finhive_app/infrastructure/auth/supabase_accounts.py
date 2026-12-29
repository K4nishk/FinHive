"""Passwords and accounts at Supabase (Q230): the `PasswordService` of Supabase sign-in.

A person's own password needs only the public key. The team calls need the project's admin key,
which opens every account: it is sent to Supabase and nowhere else. No error, log line or repr
here holds a key, a password, an email, an id or Supabase's own text. The `httpx` logger would
name ids (it logs each URL at INFO), so `setup_logging` keeps it at WARNING.
"""

from __future__ import annotations

import contextlib
import time
import uuid
from collections.abc import Callable

import httpx
import jwt

from finhive_app.application.interfaces.identity import (
    AccountMissingError,
    EmailRefusedError,
    EmailTakenError,
    InvalidCredentialsError,
    PasswordChangeUnknownError,
    PasswordRefusedError,
    SignInServiceError,
    TeamKeyMissingError,
)

# insufficient_aal: the account has a second factor on, and a password alone may not change it.
_REFUSED = {(422, "weak_password"), (422, "same_password"), (401, "insufficient_aal")}


# How Supabase says that the text is no email address. FinHive makes the password itself, so only
# the email can be malformed when it makes an account.
_BAD_EMAIL = ("validation_failed", "email_address_invalid")


def _issued_at(token: str) -> int | None:
    """The token's `iat`. Unverified: the token came from Supabase itself, over TLS."""
    try:
        iat = jwt.decode(token, options={"verify_signature": False}).get("iat")
    except (jwt.PyJWTError, ValueError):
        return None
    return int(iat) if type(iat) in (int, float) else None


def _json(response: httpx.Response) -> dict | None:
    """The body when it is a JSON object, else None."""
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _uuid(value: object) -> str:
    """The id in its one plain form, safe in a URL path."""
    try:
        return str(uuid.UUID(value))  # type: ignore[arg-type]
    except (ValueError, TypeError, AttributeError):
        raise SignInServiceError("not a user id") from None


def _ok(response: httpx.Response) -> dict:
    """The body of a success; every success here is a 200 with a JSON object."""
    data = _json(response)
    if data is not None and response.status_code == 200:
        return data
    reason = (response.status_code, (data or {}).get("error_code"))
    if reason in _REFUSED:
        raise PasswordRefusedError("password refused")
    if reason == (422, "email_exists"):
        raise EmailTakenError("email exists")
    if reason == (404, "user_not_found"):
        raise AccountMissingError("no such account")
    raise SignInServiceError("unexpected answer")


class SupabasePasswordService:
    def __init__(
        self,
        url: str,
        anon_key: str,
        admin_key: str | None = None,
        client: httpx.Client | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._base = f"{url.rstrip('/')}/auth/v1"
        self._anon_key = anon_key
        self._admin_key = admin_key
        self._client = client or httpx.Client(timeout=10.0)
        self._clock = now
        self._ahead = 0.0  # Supabase's clock minus ours, from the last token opened here

    def now(self) -> int:
        """Rounded down twice (`iat` is whole seconds, and the answer took time to arrive), so a
        token issued from now on is never older than this."""
        return int(self._clock() + self._ahead)

    @property
    def team_ready(self) -> bool:
        return bool(self._admin_key)

    def _send(self, method: str, path: str, key: str, token: str | None = None, **request):
        headers = {"apikey": key}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        try:
            return self._client.request(method, self._base + path, headers=headers, **request)
        except (httpx.HTTPError, ValueError):  # ValueError: text that cannot be encoded
            raise SignInServiceError("sign-in service unreachable") from None

    # --- the person's own password (no admin key) ---------------------------------------------

    def _open_session(self, user_id: str, email: str, password: str) -> str | None:
        """A new session's access token, or None when the password is wrong."""
        response = self._send(
            "POST",
            "/token",
            self._anon_key,
            params={"grant_type": "password"},
            json={"email": email, "password": password},
        )
        data = _json(response) or {}
        # Older versions have no `error_code`, only `error`.
        code = data.get("error_code", data.get("error"))
        if response.status_code == 400 and code in ("invalid_credentials", "invalid_grant"):
            return None
        token, user = data.get("access_token"), data.get("user")
        if response.status_code != 200 or not isinstance(token, str) or not token:
            raise SignInServiceError("unexpected answer")
        if not isinstance(user, dict) or user.get("id") != user_id:
            self._end(token, "local")
            raise SignInServiceError("another account answered")
        issued_at = _issued_at(token)
        if issued_at is not None:
            self._ahead = issued_at - self._clock()
        return token

    def _end(self, token: str, scope: str) -> None:
        """Best effort: a session that stays open here is known to nobody and expires."""
        with contextlib.suppress(SignInServiceError):
            self._send("POST", "/logout", self._anon_key, token, params={"scope": scope})

    def password_is_right(self, user_id: str, email: str, password: str) -> bool:
        token = self._open_session(user_id, email, password)
        if token is None:
            return False
        self._end(token, "local")
        return True

    def change_own_password(self, user_id: str, email: str, current: str, new: str) -> None:
        token = self._open_session(user_id, email, current)
        if token is None:
            raise InvalidCredentialsError("invalid credentials")
        scope = "local"
        try:
            _ok(
                self._send(
                    "PUT",
                    "/user",
                    self._anon_key,
                    token,
                    json={"password": new, "current_password": current},
                )
            )
            scope = "global"  # the change ended the other sessions; this ends the one used too
        except SignInServiceError:
            raise PasswordChangeUnknownError("no clear answer to the change") from None
        finally:
            self._end(token, scope)

    # --- other people's accounts (admin key) --------------------------------------------------

    def _admin(self, method: str, user_id: str | None = None, **request) -> httpx.Response:
        if not self._admin_key:
            raise TeamKeyMissingError("no admin key")
        path = "/admin/users" + ("" if user_id is None else f"/{_uuid(user_id)}")
        # The new key is read from `apikey`; the old service_role key needs the bearer form too.
        return self._send(method, path, self._admin_key, self._admin_key, **request)

    def create_account(self, email: str, password: str) -> str:
        account = {"email": email, "password": password, "email_confirm": True}
        response = self._admin("POST", json=account)
        code = (_json(response) or {}).get("error_code")
        if response.status_code in (400, 422) and code in _BAD_EMAIL:
            raise EmailRefusedError("not an email address")
        return _uuid(_ok(response).get("id"))

    def delete_account(self, user_id: str) -> None:
        _ok(self._admin("DELETE", user_id))

    def set_password(self, user_id: str, password: str) -> None:
        _ok(self._admin("PUT", user_id, json={"password": password}))

    def email_of(self, user_id: str) -> str | None:
        if not self._admin_key:
            return None
        response = self._admin("GET", user_id)
        if response.status_code == 404:  # deleted in the dashboard
            return None
        email = _ok(response).get("email")
        return email if isinstance(email, str) and email else None
