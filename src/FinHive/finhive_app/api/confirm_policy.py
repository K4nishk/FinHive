"""Who may confirm an Ask FinHive proposal (lane ASK-WEB, Q197a: "as by hand").

A role may confirm a proposal exactly when it could make that same change itself on the normal
route. There is no table of roles here: for each kind of proposal this module names the normal
route and READS the role that route asks for (`require_role` tags its dependency with `minimum`),
so a change to a route's role changes Ask FinHive's with it.

- a new security (`Create`): by hand `POST /api/securities`, which writes the security at once. So whoever may
  create a security may confirm.
- an edit of a security's names or amount (`Update`): by hand `PATCH /api/securities/{reference_id}`, which
  writes at once. So whoever may edit a security may confirm.
- everything else (an extension, a batch extension, and any kind this module does not know): by
  hand a bookkeeper only PROPOSES, and a report waits for the owner (R4.4, Q74), so applying it is
  the approvals route's own rule: `POST /api/approvals/{report_id}/approve`. A kind that is not
  listed here is treated the same way, so a new proposal kind is owner-only until someone says
  otherwise (fail closed).

A deposit follows the same rule. Its by-hand routes (`/api/deposits`) ask for the same roles as the
securities ones, which are read here for both; `test_api_agent_deposits.py` holds the two equal.

The change itself is applied by the approval engine in every case (`approvals.approve`): one
tested apply path, the report's `If-Match` version, the conflict checks and the decision record
(`decided_by` is the person who confirmed). This module only answers "may this role?".
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi.routing import APIRoute

from finhive_app.application.interfaces.identity import Role, at_least
from finhive_app.domain.value_objects.status import CalculationMode

# The normal route a person would use by hand for the kinds whose by-hand route writes at once.
_BY_HAND: dict[CalculationMode, tuple[str, str]] = {
    CalculationMode.CREATE: ("POST", "/api/securities"),
    CalculationMode.UPDATE: ("PATCH", "/api/securities/{reference_id}"),
}
# Where every other kind is decided by hand.
_DECIDE: tuple[str, str] = ("POST", "/api/approvals/{report_id}/approve")


def _minimums(dependant: Any) -> list[Role]:
    found: list[Role] = []
    for sub in dependant.dependencies:
        minimum = getattr(sub.call, "minimum", None)
        if isinstance(minimum, Role):
            found.append(minimum)
        found.extend(_minimums(sub))
    return found


def _api_routes(routes: Any) -> Iterator[APIRoute]:
    """Every route, whether the app lists them flat (older FastAPI) or as included routers."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        else:
            inner = getattr(route, "original_router", None) or getattr(route, "router", None)
            if inner is not None:
                yield from _api_routes(inner.routes)


def role_of_route(app: Any, method: str, path: str) -> Role:
    """The lowest role the route accepts, read from the route's own role dependency."""
    for route in _api_routes(app.routes):
        if route.path == path and method in route.methods:
            roles = _minimums(route.dependant)
            if roles:
                return max(roles, key=lambda r: (r is Role.OWNER, r is Role.BOOKKEEPER))
    raise RuntimeError(f"no role found on {method} {path}")


class ConfirmPolicy:
    """Answers, for a role and a proposal's kind, "could this role make that change by hand?"."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._cache: dict[CalculationMode | None, Role] = {}

    def _role(self, key: CalculationMode | None) -> Role:
        """`key` is a by-hand kind, or None for "decided on the approvals route"."""
        if key not in self._cache:
            method, path = _BY_HAND[key] if key is not None else _DECIDE
            self._cache[key] = role_of_route(self._app, method, path)
        return self._cache[key]

    def role_for(self, mode: CalculationMode) -> Role:
        return self._role(mode if mode in _BY_HAND else None)  # unlisted kinds share one answer

    def may_confirm(self, role: Role, mode: CalculationMode) -> bool:
        return at_least(role, self.role_for(mode))

    def lowest_role(self) -> Role:
        """The lowest role that could confirm any kind. A role below it is refused (403) before
        anything about a turn is looked up."""
        roles = [self._role(key) for key in (*_BY_HAND, None)]
        return min(roles, key=lambda r: (r is not Role.VIEWER, r is Role.OWNER))
