"""Serve the built web app (`web/dist`) from the API the desktop hosts (wave 4b, lane 4b-1; Q95).

The owner opens `http://127.0.0.1:8765/` while the desktop runs. The page and the API share one
origin, so there is no CORS and the Host guard (`host_guard`) covers both.

- A GET or HEAD for a path that is not under `/api/` is answered here, before routing:
  a real file under the `dist` folder is served with its content type; a missing path that
  looks like a file (under `/assets/`, or with an extension) is 404; any other path gets
  `index.html` (the single-page app's fallback). `/api` and everything under it is never touched:
  an unknown API path keeps the API's JSON 404 and a wrong method on it keeps its 405.
- Any other method on a non-API path is 405.
- A path that tries to leave the folder (`..`, a backslash, a drive letter, a NUL, a symlink that
  points outside) is 404 with the API's JSON body, whatever the folder holds.
- With no `dist/index.html` the answer is a short plain page saying the web app is not built (503).
  The desktop and the API keep running, and a build made later is served without a restart.
- Every HTML (and SVG) response carries a strict Content-Security-Policy, and every response here
  carries `nosniff`, `no-store`, no referrer and the three hardening headers
  (`HARDENING_HEADERS` in `middleware.py`: `Permissions-Policy`, `Cross-Origin-Opener-Policy`,
  `Cross-Origin-Resource-Policy`).

This module opens no socket and makes no outbound call: it only reads files under one folder.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi.responses import FileResponse, PlainTextResponse, Response

from loan_manager.api.errors import problem_response
from loan_manager.api.middleware import HARDENING_HEADERS

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

WEB_DIST_ENV = "FINHIVE_WEB_DIST"

# Strict by default. Styles are the one place it is relaxed, and only as far as a real browser
# proved necessary (INSIGHTS, lane 4b-1). Under a plain `style-src 'self'` Chromium blocked 26
# `<style>` elements the grid library and the toast library write into the page (every violation
# was `style-src-elem`, none `style-src-attr`). So `<style>` elements may be inline, and style
# attributes stay refused: `style-src` (which governs attributes) is still 'self'. Script is never
# relaxed.
CSP_STYLE_SRC = "style-src 'self'; style-src-elem 'self' 'unsafe-inline'"
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "connect-src 'self'",
        "img-src 'self' data:",
        CSP_STYLE_SRC,
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
    ]
)

NOT_BUILT_TEXT = (
    "The FinHive web app is not built, so there is no page to show here.\n"
    "Build it (npm ci, then npm run build, in the web folder) or use a release that includes it.\n"
    "The desktop and its API are running.\n"
)

# Explicit, never `mimetypes`: on Windows it reads the registry, where `.js` can be text/plain.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}
OCTET_STREAM = "application/octet-stream"
CSP_SUFFIXES = frozenset({".html", ".svg"})  # a document a browser can run script from

STATIC_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    **HARDENING_HEADERS,
}


def default_web_dist() -> Path:
    """`FINHIVE_WEB_DIST` if set, else `web/dist` at the repository root (this file lives in
    `<root>/src/Loan Manager/loan_manager/api/`). A release that carries the build points the env
    var at it."""
    override = os.environ.get(WEB_DIST_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parents[4] / "web" / "dist"


def is_api_path(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


def _unsafe(parts: list[str]) -> bool:
    return any(
        part == ".." or "\\" in part or "\x00" in part or ":" in part for part in parts
    )


def _looks_like_file(parts: list[str]) -> bool:
    """A path the page would only ask for as a file: under `/assets/`, or ending in an extension.
    Client routes have neither, so they keep the single-page fallback."""
    if not parts:
        return False
    return parts[0] == "assets" or bool(PurePosixPath(parts[-1]).suffix)


def _file_response(path: Path, content_type: str, *, with_csp: bool) -> Response:
    headers = dict(STATIC_HEADERS)
    if with_csp:
        headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    return FileResponse(path, media_type=content_type, headers=headers)  # HEAD: no body is sent


class StaticWebMiddleware:
    """ASGI middleware: answers non-API GET and HEAD requests from `dist`, passes the rest on."""

    def __init__(self, app: ASGIApp, dist: Path | None = None) -> None:
        self.app = app
        self._dist = dist

    @property
    def dist(self) -> Path:
        return default_web_dist() if self._dist is None else self._dist

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if scope["type"] != "http" or is_api_path(path):
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET")).upper()
        if method not in ("GET", "HEAD"):
            refusal = problem_response(
                405,
                "method_not_allowed",
                "Method not allowed",
                headers={**STATIC_HEADERS, "Allow": "GET, HEAD"},
            )
            await refusal(scope, receive, send)
            return
        response = self._answer(path)
        await response(scope, receive, send)

    def _answer(self, path: str) -> Response:
        root = self.dist
        index = root / "index.html"
        if not index.is_file():
            return PlainTextResponse(
                NOT_BUILT_TEXT, status_code=503, headers=dict(STATIC_HEADERS)
            )
        parts = [part for part in path.split("/") if part not in ("", ".")]
        if _unsafe(parts):
            return problem_response(404, "not_found", "Not found", headers=dict(STATIC_HEADERS))
        candidate = root.joinpath(*parts) if parts else index
        try:
            resolved = candidate.resolve()
            inside = resolved.is_relative_to(root.resolve())
        except (OSError, ValueError):
            inside = False
            resolved = candidate
        if not inside:
            return problem_response(404, "not_found", "Not found", headers=dict(STATIC_HEADERS))
        if resolved.is_file():
            suffix = resolved.suffix.lower()
            return _file_response(
                resolved,
                CONTENT_TYPES.get(suffix, OCTET_STREAM),
                with_csp=suffix in CSP_SUFFIXES,
            )
        if _looks_like_file(parts):
            # A stale asset name after a rebuild, a favicon: a 404, not an HTML page in its place.
            return problem_response(404, "not_found", "Not found", headers=dict(STATIC_HEADERS))
        # A client route (`/securities`, `/securities/2026_01_001`): the single-page app's fallback.
        return _file_response(index, CONTENT_TYPES[".html"], with_csp=True)


__all__ = [
    "CONTENT_SECURITY_POLICY",
    "NOT_BUILT_TEXT",
    "WEB_DIST_ENV",
    "StaticWebMiddleware",
    "default_web_dist",
    "is_api_path",
]
