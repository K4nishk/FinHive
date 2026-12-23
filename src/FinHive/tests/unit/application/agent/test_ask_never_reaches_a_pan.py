"""Q217, Q220: Ask FinHive never sees a PAN. Its code, and everything that code imports, neither
imports the PAN modules nor reads `uow.people`."""

from __future__ import annotations

import ast
from pathlib import Path

import finhive_app

from tests.unit.application.agent.test_propose_no_security_write import (
    _module_path,
    _package_of,
    _resolve_import,
)

ROOT = Path(finhive_app.__file__).parent
PAN_MODULES = {
    ROOT / "application/use_cases/people/pans.py",
    ROOT / "application/use_cases/people/import_pans.py",
    ROOT / "infrastructure/repositories/sqlalchemy_person_pan_repo.py",
    ROOT / "api/routers/people.py",
}


def _problems(source: str) -> list[str]:
    return [
        ".people" for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Attribute) and n.attr == "people"
    ] + [
        "person_pans" for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Constant) and n.value in ("person_pans", "people")
    ]


def _reached(start: list[Path]) -> set[Path]:
    seen, todo = set(), list(start)
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for dotted in _resolve_import(node, _package_of(path, ROOT)):
                    found = _module_path(dotted, ROOT)
                    if found is not None:
                        todo.append(found)
    return seen


def test_nothing_ask_is_made_of_touches_a_pan():
    agent = [
        *(ROOT / "application/agent").rglob("*.py"),
        *(ROOT / "application/use_cases/agent").rglob("*.py"),
    ]
    assert len(agent) > 20  # the folders are where this test thinks they are
    reached = _reached(agent)
    assert not reached & PAN_MODULES
    reached.discard(ROOT / "infrastructure/database/models.py")  # where the table is defined
    assert {p.name: _problems(p.read_text()) for p in reached if _problems(p.read_text())} == {}


def test_the_check_would_notice():
    assert _problems("def f(uow):\n    return uow.people.get_all()\n") == [".people"]
    assert ROOT / "application/use_cases/people/pans.py" in _reached(
        [ROOT / "application/use_cases/people/import_pans.py"]
    )
