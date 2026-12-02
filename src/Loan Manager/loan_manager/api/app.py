"""Wave 0 contract: the shape of the FastAPI service.

Target path: src/Loan Manager/loan_manager/api/  (app.py, deps.py, errors.py, models/common.py)
Built by: the wave 2 platform lane (KCH-102, 104, 120, 121). Fixed now so lanes D and E
and every wave 3 lane write routers, models and tests against the same names.

The API is a presentation layer, next to PySide6. A route parses the request,
calls a use case that already exists, and maps its DTO to a response model.
No business rule lives in a route. Conventions: API_CONVENTIONS.md.

Run, local phase (the launcher starts it):
    uvicorn loan_manager.api.app:app --host 127.0.0.1 --port 8765
Hosted phase (later): a Vercel Python entry point, api/index.py, re-exports `app`.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Generic, Optional, TypeVar

from fastapi import APIRouter, Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from loan_manager.application.interfaces.identity import (
    ForbiddenError,
    IdentityError,
    InvalidCredentialsError,
    InvalidTokenError,
    NoMembershipError,
    Principal,
    Role,
    TokenExpiredError,
    require,
)

API_VERSION = "0.1.0"
LOCAL_HOST = "127.0.0.1"  # never 0.0.0.0 in the local phase
LOCAL_PORT = 8765

# One router per service. Wave 3 lanes each own exactly one of these files:
# loan_manager/api/routers/<name>.py, each exporting `router = APIRouter(...)`.
ROUTERS: dict[str, str] = {
    "identity": "/api/me",
    "loans": "/api/loans",
    "lookups": "/api/lookups",
    "imports": "/api/imports",
    "calculations": "/api/calculations",
    "reports": "/api/reports",
    "approvals": "/api/approvals",
    "admin": "/api/admin",
    "agent": "/api/agent",
}

T = TypeVar("T")


# --- shared response models -----------------------------------------------------


class Problem(BaseModel):
    """Every error body (RFC 9457, application/problem+json). `code` is stable and
    is what clients branch on. `detail` never holds a name, a group or an amount."""

    type: str = "about:blank"
    title: str
    status: int
    code: str
    detail: Optional[str] = None


class MeResponse(BaseModel):
    user_id: str
    org_id: str
    org_name: str
    role: Role
    features: list[str] = Field(default_factory=list)


class Page(BaseModel, Generic[T]):
    """Every list response. Cursor paging (ARB design decision 05)."""

    items: list[T]
    total: Optional[int] = None
    next_cursor: Optional[str] = None


class HealthResponse(BaseModel):
    status: str  # "ok"
    version: str
    recovery_pending: bool = False


# --- dependencies -----------------------------------------------------------------


def get_container(request: Request) -> Any:
    """The desktop's DI Container, put on app.state by create_app."""
    return request.app.state.container


ContainerDep = Annotated[Any, Depends(get_container)]


def get_principal(
    container: ContainerDep,
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    """Bearer token -> IdentityProvider.verify -> MembershipRepository.for_user -> Principal."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise InvalidTokenError("missing bearer token")
    identity = container.identity_provider().verify(authorization[7:].strip())
    membership = container.memberships().for_user(identity.user_id)
    if membership is None or not membership.active:
        raise NoMembershipError(identity.user_id)
    return Principal(
        user_id=identity.user_id,
        email=identity.email,
        org_id=membership.org_id,
        org_name=membership.org_name,
        role=membership.role,
    )


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def require_role(minimum: Role) -> Callable[..., Principal]:
    """Route dependency, used as `Annotated[Principal, Depends(require_role(Role.OWNER))]`."""

    def dependency(principal: PrincipalDep) -> Principal:
        require(principal, minimum)
        return principal

    return dependency


OwnerDep = Annotated[Principal, Depends(require_role(Role.OWNER))]
BookkeeperDep = Annotated[Principal, Depends(require_role(Role.BOOKKEEPER))]


# --- errors -------------------------------------------------------------------------

_IDENTITY_ERRORS: dict[type[IdentityError], tuple[int, str, str]] = {
    InvalidCredentialsError: (401, "invalid_credentials", "Email or password is wrong"),
    TokenExpiredError: (401, "token_expired", "Session expired"),
    InvalidTokenError: (401, "invalid_token", "Not signed in"),
    NoMembershipError: (403, "no_membership", "No access to this organisation"),
    ForbiddenError: (403, "forbidden", "Your role cannot do this"),
}


def problem_response(status: int, code: str, title: str, detail: str | None = None) -> JSONResponse:
    body = Problem(title=title, status=status, code=code, detail=detail)
    return JSONResponse(
        status_code=status,
        content=body.model_dump(),
        media_type="application/problem+json",
    )


def _identity_handler(_request: Request, exc: Exception) -> JSONResponse:
    for error_type in type(exc).__mro__:
        if error_type in _IDENTITY_ERRORS:
            status, code, title = _IDENTITY_ERRORS[error_type]
            return problem_response(status, code, title)
    return problem_response(401, "invalid_token", "Not signed in")


def _unhandled_handler(_request: Request, exc: Exception) -> JSONResponse:
    # Type name only: str(exc) can carry names or amounts (FinHive data rule).
    return problem_response(500, "internal_error", "Something went wrong", type(exc).__name__)


# --- the app ------------------------------------------------------------------------

identity_router = APIRouter(prefix=ROUTERS["identity"], tags=["identity"])
admin_router = APIRouter(prefix=ROUTERS["admin"], tags=["admin"])


_AUTH_ERRORS: dict[int | str, dict[str, Any]] = {401: {"model": Problem}, 403: {"model": Problem}}


@identity_router.get("", response_model=MeResponse, responses=_AUTH_ERRORS)
def read_me(principal: PrincipalDep) -> MeResponse:
    return MeResponse(
        user_id=principal.user_id,
        org_id=principal.org_id,
        org_name=principal.org_name,
        role=principal.role,
    )


@admin_router.get("/health", response_model=HealthResponse)
def read_health() -> HealthResponse:
    """No sign-in needed: the desktop polls it to know the API is up."""
    return HealthResponse(status="ok", version=API_VERSION)


def create_app(container: Any, extra_routers: tuple[APIRouter, ...] = ()) -> FastAPI:
    app = FastAPI(
        title="FinHive Loan Manager API",
        version=API_VERSION,
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.container = container
    app.add_exception_handler(IdentityError, _identity_handler)
    app.add_exception_handler(Exception, _unhandled_handler)
    app.include_router(identity_router)
    app.include_router(admin_router)
    for router in extra_routers:
        app.include_router(router)
    return app
