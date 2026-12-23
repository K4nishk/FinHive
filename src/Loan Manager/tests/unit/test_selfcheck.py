"""Launcher self-check (`python -m loan_manager.selfcheck`).

`run_windows.bat --smoke` and `run_mac.sh --smoke` call it. It must start the web
service's real startup path, hear it answer, stop it, exit 0, and never touch a real
data folder, key or ledger.
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

import pytest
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
    monkeypatch.setenv("FINHIVE_DATABASE_URL", "postgresql://real@example.invalid/ledger")

    selfcheck.prepare_environment(tmp_path)
    try:
        for name in (
            "FINHIVE_DB_PATH",
            "FINHIVE_KEY_VERSION",
            "FINHIVE_MASTER_KEY_V2",
            "FINHIVE_DATABASE_URL",  # a server ledger is a real ledger too (C2 review S1)
        ):
            assert name not in os.environ
        assert os.environ["FINHIVE_DATA_DIR"] == str(tmp_path)
        assert os.environ["FINHIVE_SELFCHECK"] == "1"
    finally:
        monkeypatch.delenv("FINHIVE_DATA_DIR", raising=False)
        monkeypatch.delenv("FINHIVE_SELFCHECK", raising=False)


@pytest.mark.parametrize(
    ("flag", "with_data_dir", "expected"),
    [("1", True, True), ("1", False, False), ("0", True, False), (None, True, False)],
)
def test_a_self_check_run_needs_the_flag_and_a_throwaway_data_folder(
    tmp_path, monkeypatch, flag, with_data_dir, expected
):
    if flag is None:
        monkeypatch.delenv("FINHIVE_SELFCHECK", raising=False)
    else:
        monkeypatch.setenv("FINHIVE_SELFCHECK", flag)
    if with_data_dir:
        monkeypatch.setenv("FINHIVE_DATA_DIR", str(tmp_path))
    else:
        monkeypatch.delenv("FINHIVE_DATA_DIR", raising=False)

    assert selfcheck.is_selfcheck_run() is expected


def test_the_web_service_reads_the_self_check_flag_without_the_desktop_entry_point(tmp_path):
    """DEBT row 20: `web_service.requested_port` imported the private `main._selfcheck_run`, so
    the service loaded the desktop's entry point. The flag is read here, in `selfcheck`."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("FINHIVE_")}
    env.update(
        {
            "FINHIVE_DATA_DIR": str(tmp_path),
            "FINHIVE_SELFCHECK": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(
                [str(APP_DIR), str(APP_DIR.parents[1]), os.environ.get("PYTHONPATH", "")]
            ),
        }
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from loan_manager import web_service\n"
            "print(web_service.requested_port())\n"
            "print('loan_manager.main' in sys.modules)\n",
        ],
        cwd=APP_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    port, main_loaded = result.stdout.split()
    assert port == "0"  # the self-check's free port
    assert main_loaded == "False"


def _run_code(code: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    env = {name: value for name, value in os.environ.items() if not name.startswith("FINHIVE_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(APP_DIR), str(APP_DIR.parents[1]), os.environ.get("PYTHONPATH", "")]
    )
    return subprocess.run(  # noqa: S603 - our own interpreter and our own code
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_the_self_check_runs_the_web_service_and_loads_no_desktop(tmp_path):
    result = _run_code(
        "import sys\n"
        "from loan_manager import selfcheck\n"
        "code = selfcheck.run()\n"
        "loaded = [m for m in ('loan_manager.main', 'PySide6') if m in sys.modules]\n"
        "served = 'loan_manager.web_service' in sys.modules\n"
        "print('RESULT', code, served, loaded)\n",
        tmp_path,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    assert "RESULT 0 True []" in result.stdout, result.stdout[-2000:]


def test_the_self_check_fails_when_the_service_does_not_answer(tmp_path):
    result = _run_code(
        "import sys\n"
        "from loan_manager import selfcheck, web_service\n"
        "web_service.finhive_answers = lambda port, timeout=None: False\n"
        "sys.exit(selfcheck.run())\n",
        tmp_path,
    )

    assert result.returncode == 1, result.stdout[-2000:] + result.stderr[-2000:]
    assert "SELFCHECK FAILED" in result.stderr
    assert "SELFCHECK OK" not in result.stdout
