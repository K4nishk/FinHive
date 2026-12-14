"""Parser and checker for the OWASP coverage table in docs/SECURITY_AND_LEARNINGS.md.

ARB D-19 item 23: every item of the three OWASP lists has a test or a written
reason, checked in CI. The doc's last column, "Checked by", holds either

* real pytest node ids in backticks, `tests/path/test_x.py::test_name`, or
* a sentence that starts with `Reason:` and says why there is no test yet and
  in which wave one lands.

A named id counts only if pytest RUNS it and it PASSES: not skipped, not xfailed,
not failed (no text search, no collect-only). The one exception is a strict
`test_gap_*` xfail, which may appear only after the marker `Open gaps:` in the
cell, as a labelled open gap; a gap is never coverage on its own.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[2]  # src/Loan Manager (pytest rootdir)
REPO_ROOT = SRC_DIR.parents[1]
DOC = REPO_ROOT / "docs" / "SECURITY_AND_LEARNINGS.md"

EXPECTED_ITEMS: tuple[str, ...] = (
    *(f"LLM{n:02d}" for n in range(1, 11)),
    *(f"ASI{n:02d}" for n in range(1, 11)),
    *(f"API{n}" for n in range(1, 11)),
    # OWASP Top 10:2025 for the web app (wave 4b, lane W-SEC): A01 to A10.
    *(f"A{n:02d}" for n in range(1, 11)),
)
WEB_ITEMS: tuple[str, ...] = tuple(k for k in EXPECTED_ITEMS if re.fullmatch(r"A\d{2}", k))

CHECKED_BY = "Checked by"
MIN_REASON_CHARS = 25
_ITEM_RE = re.compile(r"^(LLM\d{2}|ASI\d{2}|API\d{1,2}|A(?:0[1-9]|10))\b")
_ID_RE = re.compile(r"`([^`\s]+\.py::[^`\s]+)`")
_NODE_ID_SHAPE = re.compile(r"^tests/[\w/.\-]+\.py::[\w:\[\]\-.,= ]+$")


GAP_MARKER = "Open gaps:"
_REASON_ANCHOR = re.compile(r"(wave\s+\d|KCH-\d+|#\d+)", re.I)
_FILE_SHAPE = re.compile(r"^tests/([\w.\-]+/)*test_[\w\-]+\.py$")
# The checker's own tests run this module; naming them in the doc would recurse.
_SELF = "tests/security/test_owasp_coverage_table.py"


@dataclass
class Row:
    key: str
    checked_by: str | None  # None: the table has no such column for this row
    test_ids: list[str] = field(default_factory=list)
    gap_ids: list[str] = field(default_factory=list)
    reason: str | None = None


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_rows(text: str) -> list[Row]:
    """Every coverage row, in document order. A table's own header row says
    which column holds "Checked by"."""
    rows: list[Row] = []
    checked_col: int | None = None
    for line in text.splitlines():
        if not line.startswith("|"):
            checked_col = None
            continue
        cells = _cells(line)
        if cells and cells[0] == "Item":
            checked_col = cells.index(CHECKED_BY) if CHECKED_BY in cells else -1
            continue
        match = _ITEM_RE.match(cells[0]) if cells else None
        if not match:
            continue
        cell = None
        if checked_col is not None and 0 <= checked_col < len(cells):
            cell = cells[checked_col]
        row = Row(key=match.group(1), checked_by=cell)
        if cell:
            reason = re.search(r"Reason:\s*(.*)$", cell)
            row.reason = reason.group(1).strip() if reason else None
            covered, _, gaps = cell.partition(GAP_MARKER)
            covered = covered.split("Reason:", 1)[0]
            row.test_ids = _ID_RE.findall(covered)
            row.gap_ids = _ID_RE.findall(gaps.split("Reason:", 1)[0])
        rows.append(row)
    return rows


# --- running the named tests ---------------------------------------------------------

_RESULTS: dict[str, tuple[str, ...]] = {}  # node id -> statuses of every matching test case


def _expected(node_id: str) -> tuple[str, str]:
    parts = node_id.split("::")
    classname = ".".join([parts[0][:-3].replace("/", ".")] + parts[1:-1])
    return classname, parts[-1]


_RUN_LIMIT = 900  # seconds for one pytest run


def _text(stream: str | bytes | None) -> str:
    if isinstance(stream, bytes):  # a timeout hands back bytes on POSIX, even with text=True
        return stream.decode("utf-8", "replace")
    return stream or ""


def _pytest(args: list[str], *, verbose: bool = False) -> subprocess.CompletedProcess:
    """Run pytest. A run past _RUN_LIMIT comes back as returncode -1 holding what it printed,
    never as an exception: on Windows (#136) one run stalled and the log showed only the
    timeout. `verbose` prints each test's name as it starts, and a test still running after
    300 s dumps every thread's stack to stderr, so a stall names its test."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    cmd = [
        sys.executable, "-m", "pytest", "-v" if verbose else "-q", "-p", "no:cacheprovider",
        "-o", "addopts=", "-o", "faulthandler_timeout=300", *args,
    ]  # fmt: skip
    try:
        return subprocess.run(  # noqa: S603 - our own interpreter, fixed arguments
            cmd,
            cwd=SRC_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=_RUN_LIMIT,
            check=False,
        )
    except subprocess.TimeoutExpired as stalled:
        out, err = _text(stalled.stdout), _text(stalled.stderr)
        note = (
            f"pytest did not finish within {_RUN_LIMIT} s. Its last output:\n{out[-2000:]}\n"
            f"Its stderr (a stack dump if one test ran past 300 s):\n{err[-6000:]}"
        )
        print(note)  # shown under "Captured stdout" even if the assertion text is cut
        return subprocess.CompletedProcess(cmd, -1, note, "")


def _error_text(done: subprocess.CompletedProcess) -> str:
    if done.returncode == -1:  # a stall: keep the whole note
        return done.stdout
    return (done.stdout + done.stderr)[-800:]


def run_node_ids(ids: list[str]) -> str:
    """Collect, then run, `ids` (files already validated) and record each id's statuses
    in _RESULTS: passed, failed, skipped or xfail. An id pytest does not collect gets
    no statuses. Returns '' or the runner's error text."""
    todo = sorted({i for i in ids if i not in _RESULTS})
    if not todo:
        return ""
    files = sorted({i.split("::", 1)[0] for i in todo})
    listed = _pytest(["--collect-only", *files])
    if listed.returncode not in (0, 5):
        return _error_text(listed)
    collected = {ln.strip() for ln in listed.stdout.splitlines() if "::" in ln}
    runnable = [i for i in todo if any(c == i or c.startswith(i + "[") for c in collected)]
    seen: list[tuple[str, str, str]] = []
    # Coverage tests run with --runxfail, so an xfail marker cannot hide a failing body.
    # The labelled open gaps (test_gap_*) run normally: they must XFAIL.
    gaps = [i for i in runnable if "::test_gap_" in i]
    for batch, extra in ((gaps, []), ([i for i in runnable if i not in gaps], ["--runxfail"])):
        if not batch:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.xml"
            done = _pytest([f"--junitxml={report}", *extra, *batch], verbose=True)
            if not report.exists():
                return _error_text(done)
            for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314 - our own report
                status = "passed"
                for child in case:
                    if child.tag in ("failure", "error"):
                        status = "failed"
                    elif child.tag == "skipped":
                        status = "xfail" if child.get("type") == "pytest.xfail" else "skipped"
                seen.append((case.get("classname", ""), case.get("name", ""), status))
    for node_id in todo:
        classname, name = _expected(node_id)
        _RESULTS[node_id] = tuple(
            st
            for cl, nm, st in seen
            if cl == classname and (nm == name or nm.startswith(name + "["))
        )
    return ""


_PLATFORM_TOKENS = ("sys.platform", "os.name", "platform.system", "win32", "darwin", "linux")
_SKIP_CALLS = {"skip", "importorskip", "xfail"}


def _find_node(tree: ast.Module, parts: list[str]) -> tuple[list[ast.AST], ast.AST | None]:
    """The class(es) on the way to, and the function of, the node id `parts` (class names then
    the test name; a `[param]` suffix is already dropped)."""
    scope: ast.AST = tree
    owners: list[ast.AST] = []
    for name in parts:
        found = next(
            (
                n
                for n in getattr(scope, "body", [])
                if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == name
            ),
            None,
        )
        if found is None:
            return owners, None
        if isinstance(found, ast.ClassDef):
            owners.append(found)
        scope = found
    return owners, scope


def _module_assignments(tree: ast.Module) -> dict[str, ast.AST]:
    """Module-level `NAME = value` and `NAME: T = value`, by name."""
    found: dict[str, ast.AST] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = stmt.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and stmt.value is not None
            and isinstance(stmt.target, ast.Name)
        ):
            found[stmt.target.id] = stmt.value
    return found


def _resolved_source(node: ast.AST, names: dict[str, ast.AST]) -> str:
    """The source of `node` plus, for each module-level name in it, the source of the value that
    name is assigned (followed through further names). The repo writes a platform skip as an
    alias (`WINDOWS_ONLY = pytest.mark.skipif(not ON_WINDOWS, ...)`, `ON_WINDOWS = sys.platform
    == "win32"`), so the decorator `@WINDOWS_ONLY` carries the platform test only in its value."""
    parts: list[str] = []
    todo = [node]
    seen: set[str] = set()
    while todo:
        current = todo.pop()
        parts.append(ast.unparse(current))
        for sub in ast.walk(current):
            if isinstance(sub, ast.Name) and sub.id in names and sub.id not in seen:
                seen.add(sub.id)
                todo.append(names[sub.id])
    return " ".join(parts)


def platform_skip_problems(text: str, keys: tuple[str, ...] = WEB_ITEMS) -> list[str]:
    """Lane rule 19: the table may name no test that skips on a platform. macOS never runs the
    Windows branch, so a skip that only Windows meets would make the table fail there alone
    (#149). For each test named in the `keys` rows this reads the test's own source: a skip,
    xfail or importorskip call in its body, and a platform test (`sys.platform`, `os.name`,
    `platform.system`, a platform name) in its decorators, its class decorators or the module's
    `pytestmark`. A fixture's own skip is not seen here; the run in `find_problems` shows it on the
    platform where it happens."""
    problems = []
    for row in parse_rows(text):
        if row.key not in keys:
            continue
        for node_id in row.test_ids:
            path_text, _, rest = node_id.partition("::")
            file = SRC_DIR / path_text
            if not file.is_file():
                continue  # `find_problems` reports a missing file
            tree = ast.parse(file.read_text(encoding="utf-8"))
            parts = [p.split("[", 1)[0] for p in rest.split("::")]
            owners, func = _find_node(tree, parts)
            if func is None:
                continue  # `find_problems` reports a test pytest cannot collect
            guards: list[ast.AST] = [*owners, func]
            names = _module_assignments(tree)
            sources = [
                _resolved_source(d, names) for g in guards for d in getattr(g, "decorator_list", [])
            ]
            if "pytestmark" in names:
                sources.append(_resolved_source(names["pytestmark"], names))
            if any(tok in src for src in sources for tok in _PLATFORM_TOKENS):
                problems.append(f"{row.key}: '{node_id}' has a platform condition on it")
            for node in ast.walk(func):
                if isinstance(node, ast.Call):
                    callee = node.func
                    is_attr = isinstance(callee, ast.Attribute)
                    name = callee.attr if is_attr else getattr(callee, "id", "")
                    if name in _SKIP_CALLS:
                        problems.append(f"{row.key}: '{node_id}' can skip at run time ({name})")
                        break
    return problems


def find_problems(text: str, *, check_ids: bool = True) -> list[str]:
    """Everything wrong with the coverage table in `text`. Empty list means the
    table is complete, every named test ran and passed, and every gap is a strict xfail."""
    problems: list[str] = []
    rows = parse_rows(text)
    seen: dict[str, int] = {}
    for row in rows:
        seen[row.key] = seen.get(row.key, 0) + 1
    for key in EXPECTED_ITEMS:
        if key not in seen:
            problems.append(f"{key}: the row is missing from the coverage table")
    for key, count in seen.items():
        if count > 1:
            problems.append(f"{key}: listed {count} times")
        if key not in EXPECTED_ITEMS:
            problems.append(f"{key}: not one of the 40 OWASP items")

    named: list[tuple[str, str, bool]] = []  # (row key, id, is a labelled gap)
    for row in rows:
        if row.key not in EXPECTED_ITEMS:
            continue
        if row.checked_by is None:
            problems.append(f"{row.key}: no '{CHECKED_BY}' column")
            continue
        anchored = row.reason is not None and bool(_REASON_ANCHOR.search(row.reason))
        long_enough = row.reason is not None and len(row.reason) >= MIN_REASON_CHARS
        if not row.test_ids and not (long_enough and anchored):
            problems.append(
                f"{row.key}: '{CHECKED_BY}' names no passing test id and gives no written Reason "
                f"(at least {MIN_REASON_CHARS} characters naming 'wave N', a KCH- or a # ticket)"
            )
        for node_id in row.test_ids:
            if "test_gap_" in node_id:
                problems.append(
                    f"{row.key}: '{node_id}' is a gap test; list it after '{GAP_MARKER}'"
                )
            named.append((row.key, node_id, False))
        for node_id in row.gap_ids:
            if "::test_gap_" not in node_id:
                problems.append(
                    f"{row.key}: '{node_id}' is under '{GAP_MARKER}' but is not a test_gap_*"
                )
            named.append((row.key, node_id, True))

    shaped = []
    for key, node_id, is_gap in named:
        if node_id.split("::", 1)[0] == _SELF:
            problems.append(f"{key}: '{node_id}' is the checker itself")
        elif not _NODE_ID_SHAPE.match(node_id) or not _FILE_SHAPE.match(node_id.split("::", 1)[0]):
            problems.append(
                f"{key}: '{node_id}' is not a tests/**/test_*.py::name node id "
                "(pytest never runs it)"
            )
        else:
            shaped.append((key, node_id, is_gap))

    if check_ids and shaped:
        files = {n.split("::", 1)[0] for _k, n, _g in shaped}
        missing = {f for f in files if not (SRC_DIR / f).is_file()}
        runnable = []
        for key, node_id, is_gap in shaped:
            if node_id.split("::", 1)[0] in missing:
                problems.append(f"{key}: test file for '{node_id}' does not exist")
            else:
                runnable.append((key, node_id, is_gap))
        error = run_node_ids([n for _k, n, _g in runnable])
        if error:
            problems.append(f"pytest could not run the named tests: {error}")
            return problems
        for key, node_id, is_gap in runnable:
            statuses = _RESULTS.get(node_id, ())
            if not statuses:
                problems.append(f"{key}: pytest does not collect '{node_id}'")
            elif is_gap and set(statuses) != {"xfail"}:
                problems.append(
                    f"{key}: gap '{node_id}' must be a strict xfail, got {sorted(set(statuses))}"
                    " (a fixed gap should leave the Open gaps list)"
                )
            elif not is_gap and set(statuses) != {"passed"}:
                problems.append(f"{key}: '{node_id}' must pass; it ran as {sorted(set(statuses))}")
    return problems
