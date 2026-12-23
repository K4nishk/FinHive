"""Q208: the desktop app is gone. Qt is imported nowhere and installed by nothing.

The scan reads real `import` statements (not text), so a guard test that names a banned import
in a string does not count.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2]  # src/Loan Manager
REPO = APP_DIR.parents[1]
QT = {"PySide6", "PySide2", "PyQt6", "PyQt5", "shiboken6", "pytestqt"}
GONE = ("loan_manager.main", "loan_manager.presentation")
SCANNED = (APP_DIR / "loan_manager", APP_DIR / "tests", REPO / "web" / "e2e", REPO / "tests")


def _imported(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _offences() -> list[str]:
    found = []
    for root in SCANNED:
        for path in sorted(root.rglob("*.py")):
            if ".venv" in path.parts or "node_modules" in path.parts:
                continue
            for name in sorted(_imported(ast.parse(path.read_text(encoding="utf-8")))):
                gone = any(name == g or name.startswith(g + ".") for g in GONE)
                if gone or name.split(".")[0] in QT:
                    found.append(f"{path.relative_to(REPO).as_posix()}: {name}")
    return found


def test_the_scan_reads_the_code():
    for root in SCANNED:
        assert any(root.rglob("*.py")), root
    assert "os.path" in _imported(ast.parse("from os import path"))


def test_no_file_imports_qt_or_the_removed_desktop():
    assert _offences() == []


def test_the_desktop_folder_and_entry_point_are_gone():
    assert not (APP_DIR / "loan_manager" / "main.py").exists()
    assert not list((APP_DIR / "loan_manager").rglob("presentation/**/*.py"))


def test_no_requirements_line_installs_qt():
    listed = [
        line.split("#")[0].strip().lower()
        for line in (APP_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines()
    ]
    assert not [x for x in listed if x.startswith(("pyside", "pyqt", "pytest-qt", "shiboken"))]
