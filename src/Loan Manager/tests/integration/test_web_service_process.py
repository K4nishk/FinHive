"""Lane SYNC: `python -m loan_manager.web_service` as a real process, Qt blocked, stopped by Ctrl+C.

One run proves four things at once (one process start keeps the Windows nightly short):
- nothing on the service's path imports Qt: the child refuses and records every attempt;
- it serves the web app and its API on 127.0.0.1;
- Ctrl+C stops it cleanly: exit 0, "FinHive Web stopped.", no thread left behind;
- the ledger is intact afterwards (`PRAGMA integrity_check`).
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.sqlite_support import committed_connection

APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
CHILD = Path(__file__).with_name("_web_service_child.py")


def _env(tmp_path: Path) -> dict[str, str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(APP_ROOT),
        "FINHIVE_DATA_DIR": str(tmp_path / "data"),
        "FINHIVE_SELFCHECK": "1",  # a free port, never the real 8765
        "FINHIVE_SPEND_DIR": str(tmp_path / "spend"),
    }
    env.pop("FINHIVE_DB_PATH", None)
    if "FINHIVE_DATABASE_URL" not in env:  # a Postgres run keeps the key conftest set for it
        env.pop("FINHIVE_KEY_VERSION", None)
    return env


def test_the_service_imports_and_starts_up_with_qt_blocked_on_every_platform(tmp_path):
    """Review N4 (rule 19): the no-Qt proof must not skip with the Ctrl+C step on Windows, where
    a Windows-only import that pulled in Qt would otherwise go unseen."""
    done = subprocess.run(  # noqa: S603 - our own interpreter and test script
        [sys.executable, str(CHILD), "--import-only"],
        cwd=APP_ROOT,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout.split("RESULT ", 1)[1]) == {
        "qt_attempts": [],
        "qt_modules": [],
    }


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Ctrl+C cannot be sent to one child process on Windows (the no-Qt proof runs there in "
    "the test above); its close handler is tested with a fake kernel32 in "
    "tests/api/test_web_service.py",
)
def test_the_service_runs_without_qt_and_ctrl_c_stops_it_cleanly(tmp_path):
    data = tmp_path / "data"
    env = _env(tmp_path)
    child = subprocess.Popen(  # noqa: S603 - our own interpreter and test script
        [sys.executable, str(CHILD), "--open-browser"],
        cwd=APP_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        port = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            line = child.stdout.readline()
            if not line:
                break
            found = re.search(r"running at http://127\.0\.0\.1:(\d+)/", line)
            port = int(found.group(1)) if found else port
            if line.startswith("OPEN "):  # opened only once the server answers
                break
        assert port, child.stderr.read()
        health = httpx.get(f"http://127.0.0.1:{port}/api/admin/health", timeout=10)
        assert health.status_code == 200 and health.json()["status"] == "ok"

        child.send_signal(signal.SIGINT)
        out, err = child.communicate(timeout=30)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()

    assert child.returncode == 0, err
    assert "FinHive Web stopped." in out
    result = json.loads(out.split("RESULT ", 1)[1])
    assert result == {"code": 0, "qt_attempts": [], "qt_modules": [], "threads": []}
    with committed_connection(data / "loans.db") as ledger:
        assert ledger.execute("PRAGMA integrity_check").fetchone() == ("ok",)
