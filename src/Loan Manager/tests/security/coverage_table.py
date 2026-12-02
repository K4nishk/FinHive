"""Parser and checker for the OWASP coverage table in docs/SECURITY_AND_LEARNINGS.md.

ARB D-19 item 23: every item of the three OWASP lists has a test or a written
reason, checked in CI. The doc's last column, "Checked by", holds either

* real pytest node ids in backticks, `tests/path/test_x.py::test_name`, or
* a sentence that starts with `Reason:` and says why there is no test yet and
  in which wave one lands.

A named id counts only if pytest's own collection finds it (no text search).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[2]  # src/Loan Manager (pytest rootdir)
REPO_ROOT = SRC_DIR.parents[1]
DOC = REPO_ROOT / "docs" / "SECURITY_AND_LEARNINGS.md"

EXPECTED_ITEMS: tuple[str, ...] = (
    *(f"LLM{n:02d}" for n in range(1, 11)),
    *(f"ASI{n:02d}" for n in range(1, 11)),
    *(f"API{n}" for n in range(1, 11)),
)

CHECKED_BY = "Checked by"
MIN_REASON_CHARS = 25
_ITEM_RE = re.compile(r"^(LLM\d{2}|ASI\d{2}|API\d{1,2})\b")
_ID_RE = re.compile(r"`([^`\s]+\.py::[^`\s]+)`")
_NODE_ID_SHAPE = re.compile(r"^tests/[\w/.\-]+\.py::[\w:\[\]\-.,= ]+$")


@dataclass
class Row:
    key: str
    checked_by: str | None  # None: the table has no such column for this row
    test_ids: list[str] = field(default_factory=list)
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
            row.test_ids = _ID_RE.findall(cell)
            reason = re.search(r"Reason:\s*(.*)$", cell)
            row.reason = reason.group(1).strip() if reason else None
        rows.append(row)
    return rows


def collected_node_ids(files: list[str]) -> tuple[set[str], str]:
    """Node ids pytest collects from `files` (paths relative to SRC_DIR), and the
    collector's error text ('' when it ran clean)."""
    return _collect(tuple(sorted(set(files))))


@lru_cache(maxsize=8)
def _collect(files: tuple[str, ...]) -> tuple[set[str], str]:
    if not files:
        return set(), ""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    done = subprocess.run(  # noqa: S603 - our own interpreter, fixed arguments
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            *files,
        ],
        cwd=SRC_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    ids = {ln.strip() for ln in done.stdout.splitlines() if "::" in ln and not ln.startswith(" ")}
    error = "" if done.returncode in (0, 5) else (done.stdout + done.stderr)[-800:]
    return ids, error


def _exists(node_id: str, collected: set[str]) -> bool:
    return node_id in collected or any(c.startswith(node_id + "[") for c in collected)


def find_problems(text: str, *, check_ids: bool = True) -> list[str]:
    """Everything wrong with the coverage table in `text`. Empty list means the
    table is complete and every named test id exists."""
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
            problems.append(f"{key}: not one of the 30 OWASP items")

    named: dict[str, list[str]] = {}
    for row in rows:
        if row.key not in EXPECTED_ITEMS:
            continue
        if row.checked_by is None:
            problems.append(f"{row.key}: no '{CHECKED_BY}' column")
            continue
        has_reason = row.reason is not None and len(row.reason) >= MIN_REASON_CHARS
        if not row.test_ids and not has_reason:
            problems.append(
                f"{row.key}: '{CHECKED_BY}' names no test id and gives no written Reason "
                f"(at least {MIN_REASON_CHARS} characters, with the wave)"
            )
        for node_id in row.test_ids:
            if not _NODE_ID_SHAPE.match(node_id):
                problems.append(f"{row.key}: '{node_id}' is not a tests/...py::name node id")
            else:
                named.setdefault(node_id, []).append(row.key)

    if check_ids and named:
        files = sorted({n.split("::", 1)[0] for n in named})
        missing_files = [f for f in files if not (SRC_DIR / f).is_file()]
        for node_id, keys in named.items():
            if node_id.split("::", 1)[0] in missing_files:
                problems.append(f"{keys[0]}: test file for '{node_id}' does not exist")
        present = [f for f in files if f not in missing_files]
        collected, error = collected_node_ids(present)
        if error:
            problems.append(f"pytest could not collect the named files: {error}")
        else:
            for node_id, keys in named.items():
                if node_id.split("::", 1)[0] in missing_files:
                    continue
                if not _exists(node_id, collected):
                    problems.append(f"{keys[0]}: pytest does not collect '{node_id}'")
    return problems
