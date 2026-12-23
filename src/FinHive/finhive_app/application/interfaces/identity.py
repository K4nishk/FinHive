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


@dataclass(frozen=True)
class Membership:
    user_id: str
    org_id: str
    org_name: str
    role: Role
    active: bool = True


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
