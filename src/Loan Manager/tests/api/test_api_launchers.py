"""The launchers and the web API (wave 2 lane P, decision Q9; changed by wave 4 lane W4-0, Q84).

Since wave 4 the desktop hosts the API itself, so a launcher no longer starts a second process
for it. `--no-api` is passed on to `loan_manager.main`, which then leaves the API off. `--api`
(wave 2: serve the API instead of the desktop) is still accepted and does nothing. run_mac.sh is
run for real here, with a stub `python` that records what it is asked to run. The Windows scripts
cannot run on this machine, so they get static checks (the real run is the desktop-nightly job
on Windows).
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
DESKTOP = "-m loan_manager.main"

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
    for name in ("python3.13", "python3.12", "python3.11", "python3"):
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


def test_run_mac_with_api_is_a_no_op_and_opens_the_desktop(launcher):
    calls = launcher("--api")
    assert _last(calls)[1] == DESKTOP  # nothing is passed on: the API is on by default
    assert not [argv for _, argv in calls if "uvicorn" in argv]


def test_run_mac_without_api_still_opens_the_desktop(launcher):
    calls = launcher()
    assert _last(calls)[1] == DESKTOP
    assert not [argv for _, argv in calls if "uvicorn" in argv]


def test_run_mac_no_api_is_passed_on_to_the_desktop(launcher):
    calls = launcher("--no-api")
    assert _last(calls)[1] == f"{DESKTOP} --no-api"
    assert not [argv for _, argv in calls if "uvicorn" in argv]


def test_run_mac_api_with_demo_seeds_the_demo_ledger_and_opens_the_desktop_on_it(
    launcher, tmp_path
):
    calls = launcher("--api", "demo")
    demo_db = str(tmp_path / "demo" / "demo.db")
    seeds = [argv for _, argv in calls if "loan_manager.infrastructure.seed" in argv]
    assert len(seeds) == 1 and demo_db in seeds[0]
    assert _last(calls) == (demo_db, DESKTOP)


def test_run_mac_demo_then_api_opens_the_desktop_on_the_demo_ledger_too(launcher, tmp_path):
    calls = launcher("demo", "--api")
    assert _last(calls) == (str(tmp_path / "demo" / "demo.db"), DESKTOP)


def test_run_mac_no_api_may_come_before_or_after_demo(launcher, tmp_path):
    demo_db = str(tmp_path / "demo" / "demo.db")
    assert _last(launcher("--no-api", "demo")) == (demo_db, f"{DESKTOP} --no-api")
    assert _last(launcher("demo", "--no-api")) == (demo_db, f"{DESKTOP} --no-api")


def test_run_mac_demo_alone_is_unchanged(launcher, tmp_path):
    calls = launcher("demo")
    assert _last(calls) == (str(tmp_path / "demo" / "demo.db"), DESKTOP)


def test_run_mac_starts_no_server_of_its_own_and_never_names_every_interface():
    text = RUN_MAC.read_text()
    assert "0.0.0.0" not in text  # noqa: S104
    assert "uvicorn" not in text  # the desktop process hosts the API (Q84)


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


def test_run_windows_parses_no_api_and_hands_it_to_the_desktop():
    lines = _lines(RUN_WINDOWS)
    assert any('if /i "%~1"=="--no-api" set "NOAPI=--no-api"' in line for line in lines)
    run_app = _index(lines, ":run_app")
    desktop = _index(lines, "loan_manager.main", run_app)
    assert lines[desktop].strip() == '"%VPY%" -m loan_manager.main %NOAPI%'


def test_run_windows_accepts_api_and_does_nothing_with_it():
    text = RUN_WINDOWS.read_text(encoding="utf-8")
    assert '"--api"' not in "\n".join(_lines(RUN_WINDOWS))  # no branch looks for it
    assert ":run_api" not in text  # the wave 2 branch that served the API instead is gone
    assert "uvicorn" not in text  # the desktop process hosts the API (Q84)
    assert "0.0.0.0" not in text  # noqa: S104


def test_run_windows_self_check_still_comes_before_the_desktop_starts():
    lines = _lines(RUN_WINDOWS)
    assert _index(lines, "loan_manager.selfcheck") < _index(lines, ":run_app")


def test_run_local_windows_passes_no_api_through_to_the_desktop_launcher():
    lines = _lines(RUN_LOCAL_WINDOWS)
    assert 'if /i "%%~a"=="--web" set RUN_WEB=1' in "\n".join(lines)
    assert not any("--no-api" in line and "RUN_WEB" in line for line in lines)
    handoff = _index(lines, 'call "%~dp0src\\Loan Manager\\run_windows.bat" %*')
    assert handoff < _index(lines, "Installing")
    assert any("run_local_windows.bat --no-api" in line for line in lines[:handoff])
