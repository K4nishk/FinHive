"""Static checks on the Windows launchers (the real run is the desktop-nightly job).

cmd.exe can mis-parse batch files with LF endings, so they must be CRLF. The
discovery chain and step checks guard the "new Windows machine, no logs" bugs.
"""
from __future__ import annotations

from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = APP_DIR.parents[1]
BATS = [APP_DIR / "run_windows.bat", REPO_ROOT / "run_local_windows.bat"]


@pytest.mark.parametrize("bat", BATS, ids=lambda p: p.name)
def test_batch_file_has_only_crlf_line_endings(bat):
    data = bat.read_bytes()

    assert b"\n" in data
    assert data.count(b"\n") == data.count(b"\r\n"), "bare LF line ending found"


def test_gitattributes_forces_crlf_for_batch_files():
    text = (REPO_ROOT / ".gitattributes").read_text()

    assert "*.bat text eol=crlf" in text
    assert "*.cmd text eol=crlf" in text


@pytest.mark.parametrize("bat", BATS, ids=lambda p: p.name)
def test_python_discovery_tries_py_launcher_before_python(bat):
    text = bat.read_text()

    chain = '"py -3.13" "py -3.12" "py -3.11" "py -3" "python"'
    assert chain in text


def test_desktop_launcher_checks_pip_and_supports_smoke():
    text = (APP_DIR / "run_windows.bat").read_text()

    assert "--smoke" in text
    assert "loan_manager.selfcheck" in text
    assert "launcher.log" in text
    assert 'requirements.txt (the pip error is above)" & goto :die' in text
    assert "import PySide6, sqlalchemy, cryptography" in text
