"""The PowerShell block of `docs/USE_ON_WINDOWS.md`, Part 9, takes a client's real ledger from the
old folder to the new one. The text of the guide itself is what runs here, on Windows."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

GUIDE = Path(__file__).resolve().parents[4] / "docs" / "USE_ON_WINDOWS.md"
POWERSHELL = shutil.which("powershell") if sys.platform == "win32" else None
on_windows = pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell only")


def _block() -> str:
    part = GUIDE.read_text(encoding="utf-8").split("### Part 9:")[1].split("### Part 10:")[0]
    (block,) = [b for b in re.findall(r"```powershell\n(.*?)```", part, re.S) if "robocopy" in b]
    return block


def test_the_block_survives_a_paste_line_by_line():
    """A right-click paste sends one line at a time: a prompt would take the next line as its
    answer, and an `else` on its own line would be an error outside a script block."""
    block = _block()
    assert "Read-Host" not in block
    assert block.startswith("& {\n") and block.endswith("\n}\n")


@pytest.fixture
def pc(tmp_path):
    old, new = tmp_path / "FinHive-old", tmp_path / "FinHive" / "src" / "FinHive"
    for folder in (old / "src" / "FinHive" / "data", new / "data"):  # git and the zip bring this
        folder.mkdir(parents=True)
        (folder / "settings.json").write_text(folder.parts[-4])
    (new / "run_windows.bat").write_text("")
    return old, new


def _run(pc) -> str:
    old, new = pc
    script = new.parent / "block.ps1"
    script.write_text(f'$old = "{old}"\n{_block()}', encoding="ascii")
    done = subprocess.run(  # noqa: S603 - the system's own PowerShell, our own text
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        cwd=new, capture_output=True, text=True, timeout=120,
    )
    assert done.stderr == ""
    return done.stdout.strip()


def _ledger(folder: Path, name="finhive.db") -> Path:
    (folder / "data" / "auth").mkdir(parents=True, exist_ok=True)
    (folder / "data" / "auth" / "accounts.json").write_text("made-up accounts")
    (folder / "data" / "key_location.json").write_text("made-up place")
    (folder / "data" / name).write_bytes(b"made-up ledger" * 1000)
    return folder / "data" / name


@on_windows
def test_a_git_folder_comes_across_whole(pc):
    old, new = pc
    ledger = _ledger(old / "src" / "FinHive")
    (old / "src" / "FinHive" / ".env").write_text("FINHIVE_SPEND_DIR=E:\\x\n")

    assert _run(pc).startswith("OK: your data is copied")

    assert (new / "data" / "finhive.db").read_bytes() == ledger.read_bytes()
    assert (new / "data" / "auth" / "accounts.json").read_text() == "made-up accounts"
    assert (new / "data" / "key_location.json").exists() and (new / ".env").exists()
    assert (new / "data" / "settings.json").read_text() != (
        old / "src" / "FinHive" / "data" / "settings.json").read_text()  # the new version's own
    assert _run(pc).startswith("STOP: this FinHive already has a ledger")


@on_windows
def test_a_much_older_folder_is_found_behind_the_empty_one(pc):
    old, new = pc
    _ledger(old / "src" / "An older version", "loans.db")

    assert _run(pc).startswith("OK: your data is copied")
    assert (new / "data" / "loans.db").exists()


@on_windows
@pytest.mark.parametrize("setting", ["FINHIVE_DB_PATH=E:\\l.db", "FINHIVE_DATA_DIR = E:\\d"])
def test_a_ledger_kept_somewhere_else_stops(pc, setting):
    old, new = pc
    _ledger(old / "src" / "FinHive")
    (old / "src" / "FinHive" / ".env").write_text(f"# note\n{setting}\n")

    assert _run(pc).startswith("STOP: the old .env file keeps the ledger in another place")
    assert not (new / "data" / "finhive.db").exists()


@on_windows
def test_no_ledger_stops(pc):
    assert _run(pc).startswith("STOP: no ledger found")
