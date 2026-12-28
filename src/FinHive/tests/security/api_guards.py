"""Route inspection shared by the API security tests (OWASP API Security 2023).

Each guard takes the FastAPI app and returns a list of violations, so a test can
run it on the real app (expecting an empty list) and on a deliberately bad probe
app (expecting the violation). That second run is how we know a guard would
catch the route a wave 2-3 lane adds without its control.
"""

from __future__ import annotations

import ast
import importlib
import pkgutil
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute
from finhive_app.api.app import get_principal

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "finhive_app"
API_DIR = PACKAGE_DIR / "api"

# Wave 4, lane W-S (Q85): the three sign-in routes are how a person GETS a token, so they take
# none. They are the only routes besides health that may be public, and each is named here: a
# fourth public route fails the principal guard until it is added with a reason.
SIGN_IN_ROUTES = {
    ("POST", "/api/auth/token"),
    ("POST", "/api/auth/refresh"),
    ("POST", "/api/auth/sign-out"),
}
# Q208: the first owner is made before anyone can hold a token. The route refuses every caller but
# one on this PC, on the local service, while no account exists (tests/api/test_api_first_owner.py).
FIRST_OWNER_ROUTES = {("GET", "/api/auth/setup"), ("POST", "/api/auth/setup")}
# Lane KEY (Q213): the page asks whether FinHive is open, locked or waiting for the key's place
# before anyone can sign in. It answers one word; the saved folder only from a locked service.
KEY_STATE_ROUTE = ("GET", "/api/key/state")
PUBLIC_ROUTES = (
    {("GET", "/api/admin/health"), KEY_STATE_ROUTE} | SIGN_IN_ROUTES | FIRST_OWNER_ROUTES
)
# The one body field that names an account on a public route: the email a person signs in as.
# It is how they say WHO is signing in, not a second way to say who the caller is.
SIGN_IN_IDENTITY_FIELDS = {
    ("POST", "/api/auth/token"): {"email"},
    ("POST", "/api/auth/setup"): {"email"},  # the address the new account signs in with
    # Q226: the OWNER names the person to add. Their email and role, never the caller's: the
    # caller comes from the principal, and the role cannot be "owner".
    ("POST", "/api/account/team"): {"email", "role"},
}
# FastAPI also mounts the Swagger OAuth redirect at /docs/oauth2-redirect, outside /api (see
# test_gap_every_route_lives_under_api).
FRAMEWORK_PATHS = {"/api/openapi.json", "/api/docs", "/docs/oauth2-redirect"}


def norm(name: str) -> str:
    """lower snake_case without a leading x_: `X-Acting-Org`, `actingOrg`, `ORG_ID` all
    become acting_org / org_id style names, so one word list covers every spelling."""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return re.sub(r"[-\s.]+", "_", snake).lower().removeprefix("x_")


# A request field that names an org, user, tenant or role is a second way to say who the
# caller is. Matches org, org_id, orgId, organisation, tenant_id, x-acting-org, user_id,
# impersonate_user, owner_id, account_id, member, principal, role(s), created_by, email.
IDENTITY_FIELD = re.compile(
    r"(^|_)(org|orgs|organi[sz]ation|tenant|workspace|acting|impersonat\w*|user|users|owner|"
    r"member|account|principal|role|roles|created_by|email|sub)(_id|_ids|_name)?($|_)"
)
IDENTITY_FIELDS = {"org_id", "user_id", "role", "email", "tenant_id"}  # kept for mass assignment
URL_FIELD = re.compile(
    r"(^|_)(url|uri|link|href|callback|webhook|endpoint|host|address)s?($|_)", re.I
)
PAGE_FIELDS = {
    "limit",
    "page_size",
    "size",
    "per_page",
    "top",
    "count",
    "n",
    "take",
    "max_results",
    "max_items",
    "max",
    "rows",
    "num_results",
    "results",
    "page_limit",
    "length",
}
MASS_ASSIGNMENT_FIELDS = {"is_admin", "admin", "active", "permissions", "scopes"}
SECRET_FIELD = re.compile(
    r"(password|passwd|hash|secret|salt|private|signing|credential|cookie|bearer|_bidx|_ct$|"
    r"rowid|^pk$|internal|(^|_)(token|tokens|key|keys|apikey|api_key|otp|pin)($|_))"
)
# A sign-in route legitimately takes a password and returns tokens. It adds ("ModelName",
# "field") here, in the same PR, with a reason. Wave 4, lane W-S: the three sign-in routes
# (api/routers/auth.py). Nothing else may carry a secret-looking field.
ALLOWED_SECRET_FIELDS: set[tuple[str, str]] = {
    ("FirstOwnerRequest", "email"),  # Q208: the first owner's sign-in address
    ("FirstOwnerRequest", "password"),  # Q208: stored only as its argon2 hash
    ("SignInRequest", "email"),  # who is signing in
    ("SignInRequest", "password"),  # what they prove it with
    ("RefreshRequest", "refresh_token"),  # the token being exchanged
    ("SignOutRequest", "refresh_token"),  # the token being ended
    ("TokenResponse", "access_token"),  # what signing in is for
    ("TokenResponse", "refresh_token"),
    ("TokenResponse", "token_type"),  # "bearer": a label, not a secret
    # Cookie mode (wave 4b, lane 4b-1): the same answer with no refresh token in the body.
    ("CookieTokenResponse", "access_token"),
    ("CookieTokenResponse", "token_type"),
    # Lane W-ACCT (Q136 to Q138): a change proves the current password, and the server answers
    # the generated one ONCE (own change or the owner's reset), for the show-once dialog.
    ("PasswordChangeRequest", "current_password"),
    ("GeneratedPasswordResponse", "password"),
    # Fix cycle (Q182, step-up): the owner proves their own password before the key backup and
    # before a team reset. Checked with argon2 `verify`, never stored or logged.
    ("KeyBackupRequest", "current_password"),
    ("PasswordResetRequest", "current_password"),
    # Lane KEY (Q214, step-up): the same check before the key moves. The restore takes no
    # password: it is served only while locked, so it is not in this app's schema.
    ("MoveRequest", "current_password"),
    # Q247: the owner pastes the AI service's key. Kept encrypted, and never in an answer.
    ("AskKeyRequest", "api_key"),
    # Q243 and Q249: yes or no, never a key: is the key drive in, and should a new key be made?
    ("KeyStateResponse", "key_there"),
    ("KeyPlaceStatus", "new_key_advised"),
    # Q226: the owner adds a member (step-up, as for a reset) and switches one off or on. The
    # email and role are the new member's; the role is bookkeeper or viewer only.
    ("MemberAddRequest", "current_password"),
    ("MemberAddRequest", "email"),
    ("MemberAddRequest", "role"),
    ("MemberSwitchRequest", "current_password"),
    # Q230 (Supabase sign-in): `/password` kept nothing, so "I saved it" sends the current password
    # and the generated one back. Passed on to Supabase, never stored or logged.
    ("PasswordSavedRequest", "current_password"),
    ("PasswordSavedRequest", "new_password"),
}
# Verbs that finish, undo or accept a change: owner-only, whatever the method.
APPROVAL_PATH = re.compile(
    r"approv|reject|revert|undo|rollback|roll-back|roll_back|accept|decline|override|restore",
    re.I,
)


def _walk(routes) -> list:
    """Every concrete route. FastAPI 0.165 wraps each included router in a lazy
    `_IncludedRouter`, so `app.routes` alone holds none of them: walk those and yield
    their effective route contexts, which carry the same attributes as an APIRoute
    (path_format, methods, dependant, response_model, include_in_schema, body_field)."""
    found = []
    for route in routes:
        if isinstance(route, APIRoute):
            found.append(route)
        elif hasattr(route, "effective_candidates"):
            for candidate in route.effective_candidates():
                if hasattr(candidate, "effective_candidates"):
                    found.extend(_walk([candidate]))
                elif isinstance(getattr(candidate, "original_route", None), APIRoute):
                    found.append(candidate)
    return found


def api_routes(app: FastAPI) -> list[APIRoute]:
    return _walk(app.routes)


def other_route_paths(app: FastAPI) -> set[str]:
    """Paths of routes that are not API routes (docs, openapi, mounts)."""
    return {
        r.path
        for r in app.routes
        if not isinstance(r, APIRoute)
        and not hasattr(r, "effective_candidates")
        and hasattr(r, "path")
    }


def methods_of(route: APIRoute) -> list[str]:
    return sorted(m for m in route.methods if m not in {"HEAD", "OPTIONS"})


def depends_on(dependant: Any, target: Any) -> bool:
    return any(d.call is target or depends_on(d, target) for d in dependant.dependencies)


def has_principal(route: APIRoute) -> bool:
    return depends_on(route.dependant, get_principal)


def fill_path(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def extra_routers_from_package() -> list:
    """Routers that wave 3 lanes add as finhive_app/api/routers/<name>.py (each
    exports `router`). Empty until the first one lands."""
    package = "finhive_app.api.routers"
    if not (API_DIR / "routers").is_dir():
        return []
    module = importlib.import_module(package)
    found = []
    for info in pkgutil.iter_modules(module.__path__):
        found.append(importlib.import_module(f"{package}.{info.name}").router)
    return found


def _resolve(schema: dict, components: dict) -> dict:
    ref = schema.get("$ref")
    if ref:
        return components.get(ref.rsplit("/", 1)[-1], {})
    for key in ("allOf", "anyOf", "oneOf"):
        if key in schema and schema[key]:
            merged: dict = {"properties": {}}
            for part in schema[key]:
                merged["properties"].update(_resolve(part, components).get("properties", {}))
            return merged
    return schema


def operations(app: FastAPI):
    """(method, path, operation, components) for every operation in the OpenAPI document."""
    document = app.openapi()
    components = document.get("components", {}).get("schemas", {})
    for path, item in document.get("paths", {}).items():
        for method, op in item.items():
            yield method.upper(), path, op, components


def _iter_props(schema, components: dict, seen: frozenset = frozenset()):
    """Every (name, subschema) at any depth: nested models, arrays, anyOf and allOf."""
    if not isinstance(schema, dict):
        return
    ref = schema.get("$ref")
    if ref:
        name = ref.rsplit("/", 1)[-1]
        if name in seen:
            return
        yield from _iter_props(components.get(name, {}), components, seen | {name})
        return
    for key in ("allOf", "anyOf", "oneOf"):
        for part in schema.get(key, []):
            yield from _iter_props(part, components, seen)
    for name, sub in schema.get("properties", {}).items():
        yield name, sub
        yield from _iter_props(sub, components, seen)
    yield from _iter_props(schema.get("items"), components, seen)
    extra = schema.get("additionalProperties")
    if isinstance(extra, dict):
        yield from _iter_props(extra, components, seen)


def _freeform(schema, components: dict, seen: frozenset = frozenset()) -> bool:
    """A body (or nested part) whose keys the client chooses: a dict, or any object with
    additionalProperties other than false. Such a body can carry an org_id, a role."""
    if not isinstance(schema, dict):
        return False
    ref = schema.get("$ref")
    if ref:
        name = ref.rsplit("/", 1)[-1]
        return name not in seen and _freeform(components.get(name, {}), components, seen | {name})
    extra = schema.get("additionalProperties")
    if (extra is not None and extra is not False) or (
        schema.get("type") == "object" and "properties" not in schema and "$ref" not in schema
    ):
        return True
    parts = [schema.get("items"), *schema.get("anyOf", []), *schema.get("allOf", [])]
    parts += [schema.get("oneOf", [None])[0]] if schema.get("oneOf") else []
    parts += list(schema.get("properties", {}).values())
    return any(_freeform(p, components, seen) for p in parts if p)


def body_schemas(op: dict) -> list[dict]:
    return [m.get("schema", {}) for m in op.get("requestBody", {}).get("content", {}).values()]


def body_fields(op: dict, components: dict) -> dict[str, dict]:
    """Every property name in the request body, at any depth."""
    fields: dict[str, dict] = {}
    for schema in body_schemas(op):
        fields.update(dict(_iter_props(schema, components)))
    return fields


def freeform_body(op: dict, components: dict) -> bool:
    return any(_freeform(s, components) for s in body_schemas(op))


def request_names(op: dict, components: dict) -> list[tuple[str, str]]:
    """(where, name) for every parameter, header and body field of an operation."""
    names = [(p["in"], p["name"]) for p in op.get("parameters", [])]
    names += [("body", n) for n in body_fields(op, components)]
    return names


def identity_override_violations(app: FastAPI) -> list[str]:
    """API1: a caller's org, user or role comes from the principal only."""
    problems = []
    by_key = {(m, r.path_format): r for r in api_routes(app) for m in methods_of(r)}
    for method, path, op, components in operations(app):
        for where, name in request_names(op, components):
            if not IDENTITY_FIELD.search(norm(name)):
                continue
            if where == "body" and name in SIGN_IN_IDENTITY_FIELDS.get((method, path), ()):
                continue
            route = by_key.get((method, path))
            if where != "path":
                problems.append(
                    f"{method} {path}: {where} field '{name}' can override the principal"
                )
            elif route is None or not has_principal(route):
                problems.append(f"{method} {path}: path id '{name}' but no principal dependency")
        if freeform_body(op, components):
            problems.append(
                f"{method} {path}: the body is a free-form object (dict or additionalProperties); "
                "client-chosen keys can carry an org_id or a role"
            )
    return problems


def principal_violations(app: FastAPI) -> list[str]:
    """API5 and conventions rule 6: every route but health takes the principal."""
    return [
        f"{m} {r.path_format}: no principal dependency"
        for r in api_routes(app)
        for m in methods_of(r)
        if (m, r.path_format) not in PUBLIC_ROUTES and not has_principal(r)
    ]


def url_field_violations(app: FastAPI) -> list[str]:
    """API7: a request that carries an address is a request to fetch it."""
    problems = []
    for method, path, op, components in operations(app):
        for where, name in request_names(op, components):
            if URL_FIELD.search(name):
                problems.append(f"{method} {path}: {where} field '{name}' looks like an address")
        for name, schema in body_fields(op, components).items():
            if schema.get("format") in {"uri", "uri-reference", "hostname", "ipv4", "ipv6"}:
                problems.append(f"{method} {path}: body field '{name}' has a uri format")
        for p in op.get("parameters", []):
            if p.get("schema", {}).get("format") in {"uri", "uri-reference", "hostname"}:
                problems.append(f"{method} {path}: parameter '{p['name']}' has a uri format")
    return problems


def unbounded_page_params(app: FastAPI) -> list[str]:
    """API4: a page-size parameter without a maximum."""
    problems = []
    for method, path, op, _ in operations(app):
        for p in op.get("parameters", []):
            schema = p.get("schema", {})
            numeric = schema.get("type") == "integer" or any(
                s.get("type") == "integer" for s in schema.get("anyOf", [])
            )
            if norm(p["name"]) in PAGE_FIELDS and numeric:
                bounded = any(
                    k in schema or any(k in s for s in schema.get("anyOf", []))
                    for k in ("maximum", "exclusiveMaximum")
                )
                if not bounded:
                    problems.append(f"{method} {path}: '{p['name']}' has no maximum")
    return problems


def body_routes(app: FastAPI) -> list[str]:
    """Routes that accept a body or change state: the ones size and rate limits protect."""
    found = []
    for r in api_routes(app):
        for m in methods_of(r):
            if m not in {"GET"} or r.body_field is not None:
                found.append(f"{m} {r.path_format}")
    return found


def secret_field_violations(app: FastAPI) -> list[str]:
    """API3: no schema exposes a hash, a secret or an internal id."""
    problems = []
    components = app.openapi().get("components", {}).get("schemas", {})
    for model, schema in components.items():
        for name, prop in schema.get("properties", {}).items():
            if SECRET_FIELD.search(norm(name)) and (model, name) not in ALLOWED_SECRET_FIELDS:
                problems.append(f"{model}.{name}: looks like a secret or internal field")
            if name == "id" and prop.get("type") == "integer":
                problems.append(f"{model}.id: an internal integer id")
        if model.endswith("Request"):
            for name in schema.get("properties", {}):
                if (model, name) in ALLOWED_SECRET_FIELDS:
                    continue
                if norm(name) in MASS_ASSIGNMENT_FIELDS or IDENTITY_FIELD.search(norm(name)):
                    problems.append(f"{model}.{name}: a client may not set this")
    for method, path, op, components in operations(app):
        if method == "PATCH" and "reference_id" in body_fields(op, components):
            problems.append(f"PATCH {path}: reference_id must not be editable")
    return problems


def routes_without_response_model(app: FastAPI) -> list[str]:
    from fastapi.responses import StreamingResponse

    problems = []
    for r in api_routes(app):
        streams = isinstance(r.response_class, type) and issubclass(
            r.response_class, StreamingResponse
        )
        if r.response_model is None and r.status_code != 204 and not streams:
            problems.append(f"{methods_of(r)} {r.path_format}: no response_model")
    return problems


# --- source scans ---------------------------------------------------------------

OUTBOUND_MODULES = {
    "httpx",
    "requests",
    "urllib3",
    "aiohttp",
    "socket",
    "http.client",
    "openai",
    "ftplib",
    "smtplib",
    "websockets",
    "urllib.request",
    "websocket",
}


def imported_modules(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{a.name}" for a in node.names)
    return found


def outbound_imports(source: str) -> list[str]:
    return sorted(
        m
        for m in imported_modules(source)
        if m in OUTBOUND_MODULES or m.split(".")[0] in {"httpx", "requests", "urllib3", "aiohttp"}
    )


_CLIENT_CALLS = {
    "Client",
    "AsyncClient",
    "OpenAI",
    "AsyncOpenAI",
    "OTLPSpanExporter",
    "HTTPConnection",
    "HTTPSConnection",
}
_MODULE_HELPERS = {"get", "post", "put", "patch", "delete", "head", "request", "stream", "urlopen"}


def calls_without_timeout(source: str) -> list[str]:
    """Outbound client constructors without `timeout=`, and one-shot helpers (httpx.get,
    requests.post, urlopen) that hide the client and its timeout."""
    problems = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        owner = (
            func.value.id
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
            else ""
        )
        if name in _CLIENT_CALLS and not any(k.arg == "timeout" for k in node.keywords):
            problems.append(f"line {node.lineno}: {name}() without timeout=")
        elif name in _MODULE_HELPERS and owner in {
            "httpx",
            "requests",
            "urllib",
            "request",
            "urlopen",
        }:
            problems.append(
                f"line {node.lineno}: {owner}.{name}() is a one-shot call with no client"
            )
        elif name == "urlopen" and not any(k.arg == "timeout" for k in node.keywords):
            problems.append(f"line {node.lineno}: urlopen() without timeout=")
    return problems


def python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
