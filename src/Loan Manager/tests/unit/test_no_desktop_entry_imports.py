"""Q208 (lane WEBONLY): the web service and the API take nothing from the desktop's entry point.

What the service needs at start-up (the recovery-file check, the data-folder warning, the status
recompute) lives in `loan_manager.housekeeping`, which imports no Qt. `lint-imports` covers only
the `finhive` package, so the rule for `loan_manager` is this test.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "loan_manager"
ENTRY = "loan_manager.main"


def _imports(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def test_the_api_and_the_web_service_import_nothing_from_the_desktop_entry_point():
    service = [*(PACKAGE / "api").rglob("*.py")]
    service += [PACKAGE / f"{name}.py" for name in ("web_service", "hosted_service")]
    service += [PACKAGE / "embedded_api.py", PACKAGE / "housekeeping.py"]
    offenders = sorted(
        path.relative_to(PACKAGE).as_posix()
        for path in service
        if any(n == ENTRY or n.startswith(f"{ENTRY}.") for n in _imports(path.read_text("utf-8")))
    )

    assert offenders == []


def test_the_housekeeping_module_imports_no_qt_and_no_presentation():
    names = _imports((PACKAGE / "housekeeping.py").read_text("utf-8"))

    assert not {n for n in names if n.split(".")[0] in {"PySide6", "shiboken6"}}
    assert not {n for n in names if n.startswith("loan_manager.presentation")}
