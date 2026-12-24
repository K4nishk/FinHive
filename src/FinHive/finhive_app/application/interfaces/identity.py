"""Wave 0 contract: who is calling, and what they may do.

Target path: src/FinHive/finhive_app/application/interfaces/identity.py
Built by: lane E. Used by: the API dependencies (wave 2), the agent graph (lane F),
the desktop sign-in screen (wave 4).

A sign-in provider proves WHO someone is. The app's own `memberships` table says
WHAT they may do. So moving from the local provider to Supabase Auth is a settings
change: `auth.provider` goes from "local" to "supabase", and no role moves.

Settings block (data/settings.json):

    "auth": {
      "provider": "local",
      "local":    {"accounts_file": "data/auth/accounts.json"},
      "supabase": {"url": "https://<project>.supabase.co",
                   "anon_key_env": "SUPABASE_ANON_KEY",
                   "audience": "authenticated"}
    }

Local provider rules: three accounts (owner, bookkeeper, viewer) with argon2id
password hashes, never plaintext; it signs its own JWTs with the same claims
Supabase issues (sub, email, aud="authenticated", exp, iss), so `verify` returns
the same `VerifiedIdentity` either way. It stays in the code for tests and
offline work after Supabase arrives.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class Role(str, Enum):
    VIEWER = "viewer"
    BOOKKEEPER = "bookkeeper"
    OWNER = "owner"


_RANK = {Role.VIEWER: 0, Role.BOOKKEEPER: 1, Role.OWNER: 2}


def at_least(role: Role, minimum: Role) -> bool:
    return _RANK[role] >= _RANK[minimum]


@dataclass(frozen=True)
class SessionTokens:
    access_token: str
    refresh_token: str
    expires_at: int  # Unix seconds


@dataclass(frozen=True)
class VerifiedIdentity:
    """What a provider proves about an access token. There is no role here on
    purpose: Supabase's own `role` claim is always "authenticated" and is ignored."""

    user_id: str  # the token's `sub`
    email: str
    provider: str  # "local" or "supabase"
    issued_at: int | None = None  # the token's `iat`; None when the provider does not say


@dataclass(frozen=True)
class Membership:
    user_id: str
    org_id: str
    org_name: str
    role: Role
    active: bool = True
    must_change_password: bool = False  # Supabase sign-in: a password someone else gave (Q230)
    signed_in_after: int | None = None  # Unix seconds: an older access token is refused (Q230)


@dataclass(frozen=True)
class Principal:
    """Who is calling and what they may do. Built once per request from a
    `VerifiedIdentity` plus the caller's `Membership`."""

    user_id: str
    email: str
    org_id: str
    org_name: str
    role: Role
    must_change_password: bool = False  # a password someone else gave: nothing else until changed


class IdentityProvider(Protocol):
    name: str

    def sign_in(self, email: str, password: str) -> SessionTokens: ...

    def refresh(self, refresh_token: str) -> SessionTokens: ...

    def verify(self, access_token: str) -> VerifiedIdentity: ...

    def sign_out(self, refresh_token: str) -> None: ...


class PasswordService(Protocol):
    """Passwords and accounts at an outside sign-in service (Q230). `team_ready` is False when the
    service's admin key is not set: then only the first two calls work. Every call raises
    `SignInServiceError` when the service cannot be reached or gives an unknown answer."""

    team_ready: bool

    def now(self) -> int:
        """Unix seconds by the SERVICE's clock (its tokens' `iat`), never later than it is there.
        Known from the last session opened here; before that, this computer's clock."""

    def password_is_right(self, user_id: str, email: str, password: str) -> bool: ...

    def change_own_password(self, user_id: str, email: str, current: str, new: str) -> None:
        """Raises InvalidCredentialsError (wrong current) or PasswordRefusedError."""

    def create_account(self, email: str, password: str) -> str:
        """The new user id. Raises EmailTakenError, EmailRefusedError or PasswordRefusedError."""

    def delete_account(self, user_id: str) -> None: ...

    def set_password(self, user_id: str, password: str) -> None:
        """Also ends that person's sessions at the service. May raise PasswordRefusedError or
        AccountMissingError."""

    def email_of(self, user_id: str) -> str | None: ...


class MembershipRepository(Protocol):
    """Backed by the `memberships` table (an Alembic migration in lane E).
    Columns: user_id, org_id, org_name, role, active, created_at, updated_at."""

    def for_user(self, user_id: str) -> Membership | None: ...

    def set_role(self, user_id: str, org_id: str, role: Role) -> None: ...


# Errors. The API maps each to a status and a stable `code` (API_CONVENTIONS.md).
class IdentityError(Exception):
    """Base for every sign-in and permission failure."""


class InvalidCredentialsError(IdentityError):
    """401 invalid_credentials. One message for an unknown email and a wrong password."""


class SignInServiceError(IdentityError):
    """503 signin_unavailable. The outside sign-in service did not answer as expected."""


class PasswordChangeUnknownError(SignInServiceError):
    """The change was sent and no clear answer came back: the password may be the new one."""


class PasswordRefusedError(IdentityError):
    """409 password_refused. The sign-in service's own rules refuse the new password."""


class EmailTakenError(IdentityError):
    """409 email_exists. The sign-in service already has an account with that email."""


class EmailRefusedError(IdentityError):
    """400 invalid_address. The sign-in service says that this is no email address."""


class AccountMissingError(IdentityError):
    """404 account_missing. A member whose account was deleted at the sign-in service."""


class TeamKeyMissingError(IdentityError):
    """409 team_key_missing. The server has no admin key for the sign-in service."""


class InvalidTokenError(IdentityError):
    """401 invalid_token."""


class TokenExpiredError(InvalidTokenError):
    """401 token_expired. The client refreshes once, then asks the person to sign in."""


class NoMembershipError(IdentityError):
    """403 no_membership. A valid identity with no active membership row."""


class PasswordChangeRequiredError(IdentityError):
    """403 password_change_required. A temporary password: choose your own first (Q226)."""


class ForbiddenError(IdentityError):
    """403 forbidden. The role is below what the action needs."""

    def __init__(self, needed: Role, actual: Role) -> None:
        super().__init__(f"needs {needed.value}, caller is {actual.value}")
        self.needed = needed
        self.actual = actual


def require(principal: Principal, minimum: Role) -> None:
    """The one permission check. Endpoints and agent tools both call it."""
    if not at_least(principal.role, minimum):
        raise ForbiddenError(minimum, principal.role)


# ARB OQ-03, as data: the lowest role that may use each kind of agent tool.
# READ tools (7) -> viewer. PROPOSE tools -> bookkeeper. Approving is never a tool.
TOOL_MIN_ROLE = {"read": Role.VIEWER, "propose": Role.BOOKKEEPER}
