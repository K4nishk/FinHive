"""No HTML sink in the web app's source (wave 4b, lane W-SEC; OWASP Top 10:2025 A05).

React escapes every text it renders. That holds only while no code writes HTML by hand, so this
test scans `web/src` (not its tests) and fails on every way to do so: `dangerouslySetInnerHTML`,
`innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval` (called, aliased or
indirect), `new Function` and `Function(`, and
on an AG Grid `cellRenderer` that is not a named component (a string or a function can return
HTML, a component cannot). The scan is raw text on purpose: a comment that names a sink fails it
too, so no sink can hide behind a clever comment strip. Each self-test below feeds the scan a
mutated copy of a source tree and shows it finds the sink.

It reads files only, so it runs on every platform and never skips.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.security.coverage_table import REPO_ROOT

WEB_SRC = REPO_ROOT / "web" / "src"
ESLINT_CONFIG = REPO_ROOT / "web" / "eslint.config.js"
GRID_AND_DIALOG_TEST = WEB_SRC / "features" / "securities" / "hostileText.test.tsx"

CODE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".html"}
TEST_NAME = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")

SINKS: dict[str, re.Pattern[str]] = {
    "dangerouslySetInnerHTML": re.compile(r"\bdangerouslySetInnerHTML\b"),
    "innerHTML": re.compile(r"\binnerHTML\b"),
    "outerHTML": re.compile(r"\bouterHTML\b"),
    "insertAdjacentHTML": re.compile(r"\binsertAdjacentHTML\b"),
    "document.write": re.compile(r"\bdocument\s*\.\s*write(ln)?\b"),
    "eval(": re.compile(r"\beval\s*\("),
    "new Function": re.compile(r"\bnew\s+Function\b"),
    # `Function(code)` without `new` builds the same function; `(?<!new )` leaves `new Function(`
    # to the pattern above, so a plain `new Function(` stays one finding.
    "Function(": re.compile(r"(?<!new )(?<![\w$])Function\s*\("),
    # Any `eval` that is not a direct call: `(0, eval)(x)`, `window["eval"](x)`, `globalThis.eval`.
    "eval reference": re.compile(r"\beval\b(?!\s*\()"),
    # AG Grid options that take "a HTML string" (its overlays) or a renderer given as a string or
    # set by key (`col["cellRenderer"] = ...`): a named component is the only safe form (review N2).
    "grid HTML string": re.compile(
        r"\boverlay(?:NoRows|Loading)Template\b|\binnerRenderer\b|\[\s*[\"']cellRenderer[\"']\s*\]"
    ),
    # Ways to turn a string into DOM that are not a property assignment.
    "html parser": re.compile(r"\bcreateContextualFragment\b|\bparseFromString\b|\bsrc[dD]oc\b"),
}
# `cellRenderer: <value>`. `\b` after the name keeps `cellRendererParams` out of this pattern.
CELL_RENDERER = re.compile(r"\bcellRenderer\b\s*[:=]\s*(?P<value>[^,}\n]*)")
CELL_RENDERER_SELECTOR = re.compile(r"\bcellRendererSelector\b")
A_COMPONENT = re.compile(r"^[A-Z][A-Za-z0-9_$]*(\.[A-Z][A-Za-z0-9_$]*)*$")  # a capitalised name


def source_files(root: Path) -> list[Path]:
    """Every source file under `root` that is not a test."""
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix in CODE_SUFFIXES and not TEST_NAME.search(p.name)
    )


def sink_findings(root: Path) -> list[str]:
    found = []
    for path in source_files(root):
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(root).as_posix()
        for label, pattern in SINKS.items():
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                found.append(f"{where}:{line}: {label}")
        for match in CELL_RENDERER.finditer(text):
            value = match.group("value").strip()
            if not A_COMPONENT.match(value):
                line = text.count("\n", 0, match.start()) + 1
                found.append(f"{where}:{line}: cellRenderer is not a named component ({value!r})")
        for match in CELL_RENDERER_SELECTOR.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            found.append(f"{where}:{line}: cellRendererSelector (use cellRenderer: Component)")
    return found


def test_web_src_holds_no_html_sink_and_every_cell_renderer_is_a_component():
    files = source_files(WEB_SRC)
    assert len(files) > 30  # the scan really read the app, not an empty folder
    assert any(p.name == "SpreadsheetTab.tsx" for p in files)  # the grid, where cellRenderer lives
    assert not any(TEST_NAME.search(p.name) for p in files)  # tests are not scanned
    assert sink_findings(WEB_SRC) == []


# --- the scan itself: each sink, in a mutated copy of a source tree -------------------------


def _tree(tmp_path: Path, **files: str) -> Path:
    root = tmp_path / "src"
    root.mkdir()
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("label", "line"),
    [
        ("dangerouslySetInnerHTML", "<div dangerouslySetInnerHTML={{ __html: name }} />"),
        ("innerHTML", "node.innerHTML = name;"),
        ("outerHTML", "node.outerHTML = name;"),
        ("insertAdjacentHTML", "node.insertAdjacentHTML('beforeend', name);"),
        ("document.write", "document.write(name);"),
        ("document.write", "document . writeln(name);"),
        ("eval(", "eval(name);"),
        ("eval(", "window.eval (name);"),
        ("new Function", "const f = new Function(name);"),
        ("Function(", "const f = Function(name);"),
        ("Function(", "globalThis.Function (name)();"),
        ("eval reference", "(0, eval)(name);"),
        ("eval reference", 'window["eval"](name);'),
        ("eval reference", "const e = globalThis.eval;"),
        # AG Grid takes these as "a HTML string"; a component is the safe form (review N2).
        ("grid HTML string", "const o = { overlayNoRowsTemplate: name };"),
        ("grid HTML string", "<AgGridReact overlayLoadingTemplate={name} />"),
        ("grid HTML string", "col.innerRenderer = name;"),
        ("grid HTML string", "const p = { cellRendererParams: { innerRenderer: name } };"),
        ("grid HTML string", 'col["cellRenderer"] = name;'),
        ("html parser", "const f = range.createContextualFragment(name);"),
        ("html parser", "const d = new DOMParser().parseFromString(name, 'text/html');"),
        ("html parser", "<iframe srcDoc={name} />"),
    ],
)
def test_the_scan_finds_each_sink_in_a_mutated_copy(tmp_path, label, line):
    clean = _tree(tmp_path, **{"Clean.tsx": "export const A = () => <b>{name}</b>;\n"})
    assert sink_findings(clean) == []
    (clean / "Bad.tsx").write_text(f"export function B() {{\n  {line}\n}}\n", encoding="utf-8")
    assert sink_findings(clean) == [f"Bad.tsx:2: {label}"]


@pytest.mark.parametrize(
    "renderer",
    [
        "'<b>' + p.value + '</b>'",
        '"agGroupCellRenderer"',
        "(p) => `<i>${p.value}</i>`",
        "function (p) { return p.value; }",
        "rowActions",
        "makeRenderer()",
    ],
)
def test_a_cell_renderer_that_is_not_a_named_component_is_found(tmp_path, renderer):
    source = f"const col = {{ cellRenderer: {renderer}, width: 1 }};\n"
    root = _tree(tmp_path, **{"Grid.tsx": source})
    found = sink_findings(root)
    assert len(found) == 1 and found[0].startswith("Grid.tsx:1: cellRenderer is not a named")


def test_a_cell_renderer_component_params_and_selector_rules(tmp_path):
    ok = _tree(
        tmp_path,
        **{
            "Ok.tsx": (
                "const a = { cellRenderer: RowActions };\n"
                "const b = { cellRenderer: Parts.RowActions, cellRendererParams: { x: 1 } };\n"
                "const c = {\n  cellRenderer: RowActions,\n};\n"
            )
        },
    )
    assert sink_findings(ok) == []
    (ok / "Selector.tsx").write_text("const d = { cellRendererSelector: pick };\n")
    assert sink_findings(ok) == [
        "Selector.tsx:1: cellRendererSelector (use cellRenderer: Component)"
    ]


def test_tests_are_not_scanned_but_every_other_file_type_is(tmp_path):
    root = _tree(tmp_path, **{"a.test.tsx": "x.innerHTML = 1;\n", "b.spec.ts": "eval(1);\n"})
    assert sink_findings(root) == []
    (root / "page.html").write_text("<script>document.write(1)</script>\n")
    (root / "util.mjs").write_text("el.outerHTML = 1;\n")
    assert sink_findings(root) == ["page.html:1: document.write", "util.mjs:1: outerHTML"]


def test_a_sink_in_a_comment_fails_too(tmp_path):
    root = _tree(tmp_path, **{"Note.ts": "// never use innerHTML here\n"})
    assert sink_findings(root) == ["Note.ts:1: innerHTML"]


# --- the other two guards the table names: the lint rule and the rendering test ------------


def test_eslint_refuses_dangerously_set_inner_html_and_the_other_sinks_as_errors():
    config = ESLINT_CONFIG.read_text(encoding="utf-8")
    assert re.search(r'"no-restricted-syntax":\s*\[\s*"error"', config)
    for selector in ("dangerouslySetInnerHTML", "innerHTML", "outerHTML", "insertAdjacentHTML"):
        assert selector in config, selector
    assert "eval" in config and "Function" in config and "document" in config
    # review S2: `Function(x)` without `new`, and an `eval` that is not a plain call
    assert "CallExpression[callee.name='Function']" in config
    assert "Identifier[name='eval']" in config
    assert "MemberExpression[computed=true][property.value='eval']" in config


def test_the_hostile_text_rendering_test_exists_and_names_both_payloads():
    text = GRID_AND_DIALOG_TEST.read_text(encoding="utf-8")
    assert "<img src=x onerror=alert(1)>" in text
    assert "<script>alert(1)</script>" in text
    assert "img, script" in text  # it looks for an element made from the text
    assert 'findByRole("dialog")' in text  # and covers the dialog as well as the grid
