"""Wave 2, lane P (decision Q9): the `--api` launcher flag (scope item 8).

`run_mac.sh --api` and `run_windows.bat --api` serve the API on 127.0.0.1:8765 instead of
opening the desktop; the default launch is unchanged. run_mac.sh is run for real here, with
a stub `python` that records what it is asked to run. The Windows scripts cannot run on this
machine, so they get static checks (the real run is the desktop-nightly job on Windows).
"""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = APP_DIR.parents[1]
RUN_MAC = APP_DIR / "run_mac.sh"
RUN_WINDOWS = APP_DIR / "run_windows.bat"
RUN_LOCAL_WINDOWS = REPO_ROOT / "run_local_windows.bat"
UVICORN_ARGS = "-m uvicorn loan_manager.api.app:app --host 127.0.0.1 --port 8765 --no-access-log"

# ---- run_mac.sh, run for real with a stub python ---------------------------------------------

STUB = """#!/bin/bash
# Records every call as `FINHIVE_DB_PATH|arguments`, and plays just enough of python and venv.
echo "${FINHIVE_DB_PATH:-}|$*" >> "$STUB_LOG"
case "$1" in
  -c) echo "3.13" ;;
  -m)
    if [ "$2" = "venv" ]; then
      mkdir -p "$3/bin"
      printf 'export PATH="%s/bin:$PATH"\\n' "$3" > "$3/bin/activate"
      cp "$0" "$3/bin/python"
      printf '#!/bin/bash\\nexit 0\\n' > "$3/bin/pip"
      chmod +x "$3/bin/python" "$3/bin/pip"
    fi ;;
esac
exit 0
"""


@pytest.fixture
def launcher(tmp_path):
    if sys.platform == "win32":
        pytest.skip("run_mac.sh is a bash script for macOS and Linux")
    repo = tmp_path / "repo"
    app = repo / "src" / "Loan Manager"
    app.mkdir(parents=True)
    shutil.copy(RUN_MAC, app / "run_mac.sh")
    (app / "requirements.txt").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("python3.14", "python3.13", "python3.12", "python3.11", "python3.10", "python3"):
        stub = bin_dir / name
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.log"
    log.write_text("")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "STUB_LOG": str(log),
        "FINHIVE_DEMO_DB": str(tmp_path / "demo" / "demo.db"),
    }

    def run(*args: str) -> list[tuple[str, str]]:
        done = subprocess.run(  # noqa: S603
            ["bash", str(app / "run_mac.sh"), *args],  # noqa: S607
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        calls = [line.split("|", 1) for line in log.read_text().splitlines()]
        return [(db, argv) for db, argv in calls]

    return run


def _last(calls: list[tuple[str, str]]) -> tuple[str, str]:
    return calls[-1]


def test_run_mac_with_api_serves_the_api_on_loopback_and_does_not_open_the_desktop(launcher):
    calls = launcher("--api")
    assert _last(calls)[1] == UVICORN_ARGS
    assert not [argv for _, argv in calls if "loan_manager.main" in argv]


def test_run_mac_without_api_still_opens_the_desktop(launcher):
    calls = launcher()
    assert _last(calls)[1] == "-m loan_manager.main"
    assert not [argv for _, argv in calls if "uvicorn" in argv]


def test_run_mac_api_with_demo_seeds_the_demo_ledger_and_serves_it(launcher, tmp_path):
    calls = launcher("--api", "demo")
    demo_db = str(tmp_path / "demo" / "demo.db")
    seeds = [argv for _, argv in calls if "loan_manager.infrastructure.seed" in argv]
    assert len(seeds) == 1 and demo_db in seeds[0]
    db, argv = _last(calls)
    assert argv == UVICORN_ARGS and db == demo_db


def test_run_mac_demo_then_api_serves_the_demo_ledger_too(launcher, tmp_path):
    calls = launcher("demo", "--api")
    assert _last(calls) == (str(tmp_path / "demo" / "demo.db"), UVICORN_ARGS)


def test_run_mac_demo_alone_is_unchanged(launcher, tmp_path):
    calls = launcher("demo")
    assert _last(calls) == (str(tmp_path / "demo" / "demo.db"), "-m loan_manager.main")


def test_run_mac_never_binds_the_api_to_every_interface():
    text = RUN_MAC.read_text()
    assert "0.0.0.0" not in text  # noqa: S104
    assert "--host 127.0.0.1 --port 8765" in text


def test_run_mac_syntax_is_valid():
    if sys.platform == "win32":
        pytest.skip("run_mac.sh is a bash script for macOS and Linux")
    syntax = subprocess.run(["bash", "-n", str(RUN_MAC)], capture_output=True)  # noqa: S603, S607
    assert syntax.returncode == 0


# ---- the Windows scripts: static checks ------------------------------------------------------


def _lines(path: Path) -> list[str]:
    return [
        line.rstrip("\r")
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.strip().upper().startswith("REM ")
    ]


def _index(lines: list[str], needle: str, start: int = 0) -> int:
    found = [i for i, line in enumerate(lines) if i >= start and needle in line]
    assert found, f"no line contains {needle!r}"
    return found[0]


def test_run_windows_parses_api_and_branches_before_the_desktop_starts():
    lines = _lines(RUN_WINDOWS)
    assert any('if /i "%~1"=="--api" set "API=1"' in line for line in lines)
    run_app = _index(lines, ":run_app")
    branch = _index(lines, 'if "%API%"=="1" goto :run_api', run_app)
    desktop = _index(lines, "loan_manager.main", run_app)
    assert run_app < branch < desktop


def test_run_windows_api_branch_serves_loopback_port_8765_with_no_access_log():
    lines = _lines(RUN_WINDOWS)
    label = lines.index(":run_api")
    uvicorn = _index(lines, "uvicorn", label)
    assert lines[uvicorn].strip() == '"%VPY%" ' + UVICORN_ARGS
    assert "0.0.0.0" not in RUN_WINDOWS.read_text()  # noqa: S104
    # the API branch is its own block: it sits after the desktop's exit, so the desktop falls
    # through to `exit /b` and never into it
    assert _index(lines, "exit /b %APP_RC%") < label


def test_run_windows_self_check_still_comes_before_the_api_branch():
    lines = _lines(RUN_WINDOWS)
    assert _index(lines, "loan_manager.selfcheck") < lines.index(":run_api")


def test_run_local_windows_passes_api_through_to_the_desktop_launcher():
    lines = _lines(RUN_LOCAL_WINDOWS)
    assert 'if /i "%%~a"=="--web" set RUN_WEB=1' in "\n".join(lines)
    assert not any("--api" in line and "RUN_WEB" in line for line in lines)
    handoff = _index(lines, 'call "%~dp0src\\Loan Manager\\run_windows.bat" %*')
    assert handoff < _index(lines, "Installing")
    assert any("run_local_windows.bat --api" in line for line in lines[:handoff])
