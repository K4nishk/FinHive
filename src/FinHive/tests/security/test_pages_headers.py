"""Lane HFIX-FU, item 9 (democloud N6): the Cloudflare Pages site sends security headers.

`web/public/_headers` is copied to `dist` by `vite build` (the public folder). It carries the same
Content-Security-Policy the API sends for the pages it serves, plus `X-Content-Type-Options` and
`Referrer-Policy`. It reads files only, so it runs on every platform and never skips. The live
check is the owner's: `curl -sI https://<project>.pages.dev`.
"""

from __future__ import annotations

import re

from finhive_app.api.middleware import HARDENING_HEADERS
from finhive_app.api.static_web import CONTENT_SECURITY_POLICY

from tests.security.coverage_table import REPO_ROOT

HEADERS_FILE = REPO_ROOT / "web" / "public" / "_headers"
VITE_CONFIG = REPO_ROOT / "web" / "vite.config.ts"
INDEX_HTML = REPO_ROOT / "web" / "index.html"


def _site_headers() -> dict[str, str]:
    """The `/*` block of the file: header name (lower case) to value."""
    lines = [
        line for line in HEADERS_FILE.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    lines = [line for line in lines if not line.lstrip().startswith("#")]
    assert lines[0] == "/*", "the first rule must match every path"
    headers: dict[str, str] = {}
    for line in lines[1:]:
        assert line.startswith("  "), f"not inside the /* block: {line!r}"
        name, _, value = line.strip().partition(":")
        headers[name.strip().lower()] = value.strip()
    return headers


def test_the_site_sends_the_same_csp_as_the_api_pages():
    assert _site_headers()["content-security-policy"] == CONTENT_SECURITY_POLICY


def test_the_csp_keeps_the_fetches_on_the_site_and_forbids_framing():
    csp = _site_headers()["content-security-policy"]
    assert "connect-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp.split("style-src")[0]
    assert "unsafe-eval" not in csp


def test_the_site_sends_nosniff_and_a_referrer_policy():
    headers = _site_headers()
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"


def test_vite_still_copies_the_public_folder_to_dist():
    """`_headers` reaches `dist` only through Vite's public folder; turning it off loses it."""
    assert "publicDir" not in VITE_CONFIG.read_text(encoding="utf-8")


def test_the_page_has_no_inline_script_the_csp_would_block():
    html = INDEX_HTML.read_text(encoding="utf-8")
    scripts = re.findall(r"<script\b([^>]*)>", html)
    assert scripts, "the page has a script tag"
    assert all("src=" in attrs for attrs in scripts)  # every script is a file, none is inline
    assert not re.search(r"\son[a-z]+\s*=", html)  # no inline event handler


def test_the_site_sends_hsts_and_the_same_hardening_headers_as_the_api():
    headers = _site_headers()
    age = re.match(r"max-age=(\d+)", headers["strict-transport-security"])
    assert age and int(age[1]) >= 31536000
    for name, value in HARDENING_HEADERS.items():
        assert headers[name.lower()] == value
    assert headers["x-robots-tag"] == "noindex"  # a private tool: no search engine lists it
