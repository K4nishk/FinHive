"""Dependencies routes share: the Container, the signed-in principal, role checks, cursors.

The role always comes from the `memberships` table (rule 8), never from a token claim.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, Header, Request

from finhive_app.api.paging import RequestCursors
from finhive_app.application.interfaces.identity import (
    InvalidTokenError,
    NoMembershipError,
    PasswordChangeRequiredError,
    Principal,
    Role,
    TokenExpiredError,
    require,
)


def get_container(request: Request) -> Any:
    """The desktop's DI Container, put on app.state by create_app (or its lifespan)."""
    container = getattr(request.app.state, "container", None)
    if container is None:
        # Only a request that arrives before the lifespan has run (a test that skipped it).
        raise RuntimeError("the API container is not built yet")
    return container


ContainerDep = Annotated[Any, Depends(get_container)]


# All that a person with a temporary password may call (Q226), besides the public sign-in routes
# (sign in, refresh, sign out). Everything else that asks who is calling refuses them.
ALLOWED_BEFORE_PASSWORD_CHANGE = frozenset(
    {
        ("GET", "/api/me"),
        ("GET", "/api/account"),
        ("POST", "/api/account/password"),
        ("POST", "/api/account/password/saved"),
    }
)


def get_principal(
    request: Request,
    container: ContainerDep,
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    """Bearer token -> IdentityProvider.verify -> MembershipRepository.for_user -> Principal."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise InvalidTokenError("missing bearer token")
    provider = container.identity_provider()
    identity = provider.verify(authorization[7:].strip())
    membership = container.memberships().for_user(identity.user_id)
    if membership is None or not membership.active:
        raise NoMembershipError(identity.user_id)
    after = membership.signed_in_after
    if after is not None and (identity.issued_at is None or identity.issued_at < after):
        raise TokenExpiredError("signed out since")
    # A temporary password: the app's own sign-in knows, or the membership says so (Q230).
    check = getattr(provider, "must_change_password", None)
    must_change = membership.must_change_password or (
        check is not None and check(identity.user_id)
    )
    if must_change:
        template = getattr(request.scope.get("route"), "path_format", None)
        if (request.method, template) not in ALLOWED_BEFORE_PASSWORD_CHANGE:
            raise PasswordChangeRequiredError(identity.user_id)
    return Principal(
        user_id=identity.user_id,
        email=identity.email,
        org_id=membership.org_id,
        org_name=membership.org_name,
        role=membership.role,
        must_change_password=must_change,
    )


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def require_role(minimum: Role) -> Callable[..., Principal]:
    """Route dependency, used as `Annotated[Principal, Depends(require_role(Role.OWNER))]`."""

    def dependency(principal: PrincipalDep) -> Principal:
        require(principal, minimum)
        return principal

    # Read back by `confirm_policy` (lane ASK-WEB, Q197a): Ask FinHive's confirm asks the real
    # routes which role they need, so there is one rule and not a second table.
    dependency.minimum = minimum  # type: ignore[attr-defined]
    return dependency


OwnerDep = Annotated[Principal, Depends(require_role(Role.OWNER))]
BookkeeperDep = Annotated[Principal, Depends(require_role(Role.BOOKKEEPER))]


def get_cursors(request: Request, principal: PrincipalDep) -> RequestCursors:
    """The paging codec bound to the signed-in principal and the matched route template."""
    route = request.scope.get("route")
    template = getattr(route, "path_format", None) or request.url.path
    return RequestCursors(request.app.state.cursor_codec, principal, template)


CursorsDep = Annotated[RequestCursors, Depends(get_cursors)]
