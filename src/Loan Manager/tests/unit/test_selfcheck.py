"""Launcher self-check (`python -m loan_manager.selfcheck`).

`run_windows.bat --smoke` and `run_mac.sh --smoke` call it. It must start the
real startup path offscreen, exit 0, and never touch a real data folder, key or
ledger.
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

from loan_manager import selfcheck

APP_DIR = Path(__file__).resolve().parents[2]


def _run_selfcheck(env_extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONDONTWRITEBYTECODE": "1"}
    env.update(env_extra)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(APP_DIR), str(APP_DIR.parents[1]), env.get("PYTHONPATH", "")]
    )
    return subprocess.run(
        [sys.executable, "-m", "loan_manager.selfcheck"],
        cwd=APP_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _listing(folder: Path) -> list[str]:
    if not folder.exists():
        return []
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


def test_selfcheck_exits_zero_and_leaves_decoy_ledger_and_key_untouched(tmp_path):
    decoy_db = tmp_path / "decoy" / "loans.db"
    decoy_db.parent.mkdir()
    decoy_db.write_bytes(b"not a real ledger")
    decoy_key = base64.b64encode(b"k" * 32).decode()

    result = _run_selfcheck(
        {
            "FINHIVE_DB_PATH": str(decoy_db),
            "FINHIVE_KEY_VERSION": "1",
            "FINHIVE_MASTER_KEY_V1": decoy_key,
        }
    )

    assert result.returncode == 0, result.stderr[-2000:]
    assert "SELFCHECK OK" in result.stdout
    assert decoy_db.read_bytes() == b"not a real ledger"
    assert list(decoy_db.parent.iterdir()) == [decoy_db]


def test_selfcheck_does_not_create_files_in_the_real_data_folder():
    real_data = APP_DIR / "data"
    before = _listing(real_data)

    result = _run_selfcheck({})

    after = _listing(real_data)
    assert result.returncode == 0, result.stderr[-2000:]
    assert after == before


def test_prepare_environment_clears_real_key_and_ledger_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("FINHIVE_DB_PATH", "/real/loans.db")
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "2")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V2", "secret")

    selfcheck.prepare_environment(tmp_path)
    try:
        for name in ("FINHIVE_DB_PATH", "FINHIVE_KEY_VERSION", "FINHIVE_MASTER_KEY_V2"):
            assert name not in os.environ
        assert os.environ["FINHIVE_DATA_DIR"] == str(tmp_path)
        assert os.environ["FINHIVE_SELFCHECK"] == "1"
    finally:
        monkeypatch.delenv("FINHIVE_DATA_DIR", raising=False)
        monkeypatch.delenv("FINHIVE_SELFCHECK", raising=False)
