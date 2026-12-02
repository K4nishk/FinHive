"""App code never relies on the platform's default text encoding.

Windows' default is cp1252, so `Path.read_text()` on a UTF-8 file can crash
or misread there while passing on macOS and Linux. The first Windows CI run
(PR #79, 2026-12-01) showed exactly that in the tests. This guard scans
`loan_manager/` on every platform, so app code always names its encoding and
the Windows job can run the tests in UTF-8 mode without hiding an app bug.
"""
from __future__ import annotations

import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2] / "loan_manager"
_NOT_PATH_OPEN = {"os", "io", "codecs", "gzip", "zipfile", "tarfile"}


def _has_kw(call: ast.Call, name: str) -> bool:
    return any(k.arg == name for k in call.keywords)


def _mode(call: ast.Call, positional_index: int) -> ast.expr | None:
    for k in call.keywords:
        if k.arg == "mode":
            return k.value
    if len(call.args) > positional_index:
        return call.args[positional_index]
    return None


def _is_binary(mode: ast.expr | None) -> bool:
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value


def offences(source: str, filename: str = "<src>") -> list[str]:
    """Text-mode file I/O calls that do not name an encoding."""
    found = []
    for node in ast.walk(ast.parse(source, filename=filename)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        where = f"{filename}:{node.lineno}"
        if isinstance(func, ast.Attribute) and func.attr == "read_text":
            if not node.args and not _has_kw(node, "encoding"):
                found.append(f"{where} read_text() without encoding")
        elif isinstance(func, ast.Attribute) and func.attr == "write_text":
            if len(node.args) < 2 and not _has_kw(node, "encoding"):
                found.append(f"{where} write_text() without encoding")
        elif isinstance(func, ast.Name) and func.id == "open":
            # builtin open(file, mode, buffering, encoding)
            named = len(node.args) >= 4 or _has_kw(node, "encoding")
            if not _is_binary(_mode(node, 1)) and not named:
                found.append(f"{where} open() in text mode without encoding")
        elif isinstance(func, ast.Attribute) and func.attr == "open":
            # Path.open(mode, buffering, encoding); other modules' open() are not file text I/O
            if isinstance(func.value, ast.Name) and func.value.id in _NOT_PATH_OPEN:
                continue
            named = len(node.args) >= 3 or _has_kw(node, "encoding")
            if not _is_binary(_mode(node, 0)) and not named:
                found.append(f"{where} .open() in text mode without encoding")
    return found


def test_the_detector_flags_each_unsafe_form_and_passes_the_safe_ones():
    unsafe = "\n".join([
        "p.read_text()",
        "p.write_text(s)",
        "open(f)",
        "open(f, 'w')",
        "open(f, mode='r')",
        "p.open()",
        "p.open('a')",
    ])
    safe = "\n".join([
        "p.read_text(encoding='utf-8')",
        "p.read_text('utf-8')",
        "p.write_text(s, encoding='utf-8')",
        "p.write_text(s, 'utf-8')",
        "open(f, encoding='utf-8')",
        "open(f, 'rb')",
        "open(f, mode='wb')",
        "p.open('rb')",
        "p.open(encoding='utf-8')",
        "p.read_bytes()",
        "os.open(f, flags)",
    ])
    assert len(offences(unsafe)) == 7
    assert offences(safe) == []


def test_app_code_names_its_text_encoding_everywhere():
    found = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        rel = path.relative_to(APP_ROOT.parent).as_posix()
        found += offences(path.read_text(encoding="utf-8"), filename=rel)
    assert found == [], "pass encoding='utf-8' (or open in binary mode):\n" + "\n".join(found)
