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
from loan_manager.api.app import get_principal

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "loan_manager"
API_DIR = PACKAGE_DIR / "api"

PUBLIC_ROUTES = {("GET", "/api/admin/health")}
# FastAPI also mounts the Swagger OAuth redirect at /docs/oauth2-redirect, outside /api (see
# test_gap_every_route_lives_under_api).
FRAMEWORK_PATHS = {"/api/openapi.json", "/api/docs", "/docs/oauth2-redirect"}

# A request field with one of these names is a second way to say who the caller is.
IDENTITY_FIELDS = {
    "org",
    "org_id",
    "organisation_id",
    "organization_id",
    "tenant_id",
    "user_id",
    "owner_id",
    "member_id",
    "account_id",
    "principal",
    "role",
    "roles",
    "created_by",
    "email",
}
URL_FIELD = re.compile(
    r"(^|_)(url|uri|link|href|callback|webhook|endpoint|host|address)s?($|_)", re.I
)
PAGE_FIELDS = {"limit", "page_size", "size", "per_page", "top", "count", "n", "take"}
MASS_ASSIGNMENT_FIELDS = IDENTITY_FIELDS | {"is_admin", "admin", "active", "permissions", "scopes"}
SECRET_FIELD = re.compile(
    r"(password|passwd|hash|secret|salt|api_key|apikey|private|signing|_bidx|_ct$|rowid|^pk$|internal)",
    re.I,
)
APPROVAL_PATH = re.compile(r"approv|reject|revert", re.I)


def api_routes(app: FastAPI) -> list[APIRoute]:
    return [r for r in app.routes if isinstance(r, APIRoute)]


def methods_of(route: APIRoute) -> list[str]:
    return sorted(m for m in route.methods if m not in {"HEAD", "OPTIONS"})


def depends_on(dependant: Any, target: Any) -> bool:
    return any(d.call is target or depends_on(d, target) for d in dependant.dependencies)


def has_principal(route: APIRoute) -> bool:
    return depends_on(route.dependant, get_principal)


def fill_path(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def extra_routers_from_package() -> list:
    """Routers that wave 3 lanes add as loan_manager/api/routers/<name>.py (each
    exports `router`). Empty until the first one lands."""
    package = "loan_manager.api.routers"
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


def body_fields(op: dict, components: dict) -> dict[str, dict]:
    content = op.get("requestBody", {}).get("content", {})
    fields: dict[str, dict] = {}
    for media in content.values():
        schema = _resolve(media.get("schema", {}), components)
        fields.update(schema.get("properties", {}))
    return fields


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
            if name.lower().replace("-", "_").removeprefix("x_") not in IDENTITY_FIELDS:
                continue
            route = by_key.get((method, path))
            if where != "path":
                problems.append(
                    f"{method} {path}: {where} field '{name}' can override the principal"
                )
            elif route is None or not has_principal(route):
                problems.append(f"{method} {path}: path id '{name}' but no principal dependency")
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
            if p["name"].lower() in PAGE_FIELDS and numeric:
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
            if SECRET_FIELD.search(name):
                problems.append(f"{model}.{name}: looks like a secret or internal field")
            if name == "id" and prop.get("type") == "integer":
                problems.append(f"{model}.id: an internal integer id")
        if model.endswith("Request"):
            for name in schema.get("properties", {}):
                if name.lower() in MASS_ASSIGNMENT_FIELDS:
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
