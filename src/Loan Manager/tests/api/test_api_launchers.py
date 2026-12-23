"""The launchers: what each one starts (Q208: FinHive is the web app, on its own).

Every start, with or without `demo`, runs the web service, which opens the browser. `web`, `--api`
and `--no-api` belonged to the desktop window: they are still accepted and change nothing.
run_mac.sh is run for real here, with a stub `python` that records what it is asked to run. The
Windows scripts cannot run on this machine, so they get static checks (the real run is the
desktop-nightly job on Windows).
"""

from __future__ import annotations

import re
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
WEB = "-m loan_manager.web_service --open-browser"
WEB_START = (
    'start "FinHive Web - close to stop" /min "%VPY%" -m loan_manager.web_service '
    "--open-browser --keep-window"
)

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


@pytest.mark.parametrize("args", [(), ("web",), ("--api",), ("--no-api",), ("--api", "web")])
def test_run_mac_starts_the_web_service_whatever_old_word_it_is_given(launcher, args):
    calls = launcher(*args)

    assert _last(calls) == ("", WEB)  # the real ledger: nothing sets FINHIVE_DB_PATH
    assert not [argv for _, argv in calls if DESKTOP in argv or "uvicorn" in argv]


@pytest.mark.parametrize(
    "args",
    [("demo",), ("demo", "web"), ("web", "demo"), ("--no-api", "demo"), ("demo", "--api")],
)
def test_run_mac_demo_seeds_the_demo_ledger_and_serves_it(launcher, tmp_path, args):
    calls = launcher(*args)

    demo_db = str(tmp_path / "demo" / "demo.db")
    seeds = [argv for _, argv in calls if "loan_manager.infrastructure.seed" in argv]
    assert len(seeds) == 1 and demo_db in seeds[0] and "--replace" not in seeds[0]
    assert _last(calls) == (demo_db, WEB)


def test_run_mac_demo_reset_reseeds_the_demo_ledger_and_serves_it(launcher, tmp_path):
    calls = launcher("demo-reset")

    demo_db = str(tmp_path / "demo" / "demo.db")
    seeds = [argv for _, argv in calls if "loan_manager.infrastructure.seed" in argv]
    assert len(seeds) == 1 and seeds[0].endswith("--replace")
    assert _last(calls) == (demo_db, WEB)


def test_run_mac_starts_no_server_of_its_own_and_never_names_every_interface():
    text = RUN_MAC.read_text()
    assert "0.0.0.0" not in text  # noqa: S104
    assert "uvicorn" not in text  # the web service binds loopback itself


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


def _label(lines: list[str], name: str) -> int:
    """The line of a batch label itself (`:name`), never a `goto :name` or `call :name`."""
    found = [i for i, line in enumerate(lines) if line.strip().lower() == name.lower()]
    assert len(found) == 1, f"label {name!r} found {len(found)} times"
    return found[0]


def _take_args(args: list[str]) -> dict[str, str]:
    """`run_windows.bat`'s `:take_arg`, played in Python: each `if /i "%~1"=="<word>" set
    "<NAME>=<value>"` line, for each word on the command line (cmd's `/i` ignores case)."""
    lines = _lines(RUN_WINDOWS)
    block = lines[_label(lines, ":take_arg") + 1 : _label(lines, ":args_done")]
    rule = re.compile(r'^if /i "%~1"=="([^"]+)" set "(\w+)=([^"]*)"$')
    rules = [rule.match(line.strip()) for line in block if line.strip().startswith("if /i")]
    assert all(rules), block
    state: dict[str, str] = {}
    for arg in args:
        for found in rules:
            if arg.lower() == found.group(1).lower():
                state[found.group(2)] = found.group(3)
    return state


@pytest.mark.parametrize(
    ("args", "state"),
    [
        ([], {"SMOKE": None, "MODE": None}),
        (["web"], {"SMOKE": None, "MODE": None}),
        (["DEMO"], {"MODE": "demo"}),
        (["web", "demo-reset"], {"MODE": "demo-reset"}),
        (["--smoke"], {"SMOKE": "1"}),
    ],
)
def test_run_windows_takes_its_words(args, state):
    taken = _take_args(args)
    assert {name: taken.get(name) for name in state} == state


def test_run_windows_starts_the_service_in_a_minimised_titled_window_then_ends():
    from loan_manager.web_service import WINDOW_TITLE

    lines = _lines(RUN_WINDOWS)
    run_app = _label(lines, ":run_app")
    start = _index(lines, "loan_manager.web_service", run_app)
    assert lines[start].strip() == WEB_START
    assert f'"{WINDOW_TITLE}"' in lines[start]
    rest = [line.strip() for line in lines[start + 1 : _label(lines, ":die")]]
    assert "pause" not in rest  # the launcher's own window closes; the service window stays
    assert any(line.startswith("exit /b 0") for line in rest)
    between = lines[run_app:start]
    assert not [line for line in between if "goto" in line]  # nothing routes around the start


def test_run_windows_starts_after_the_demo_step_and_the_self_check():
    lines = _lines(RUN_WINDOWS)
    run_app = _label(lines, ":run_app")
    assert _index(lines, "loan_manager.selfcheck") < run_app  # --smoke ends before
    assert _label(lines, ":seed_done") < run_app


def test_run_windows_has_no_desktop_and_no_server_of_its_own():
    text = RUN_WINDOWS.read_text(encoding="utf-8")
    assert "loan_manager.main" not in text
    assert "-m uvicorn" not in text  # the web service binds loopback itself
    assert "0.0.0.0" not in text  # noqa: S104


def test_run_local_windows_hands_its_words_to_the_app_launcher():
    lines = _lines(RUN_LOCAL_WINDOWS)
    assert 'if /i "%%~a"=="--web" set RUN_WEB=1' in "\n".join(lines)
    handoff = _index(lines, 'call "%~dp0src\\Loan Manager\\run_windows.bat" %*')
    assert handoff < _index(lines, "Installing")
    assert not any("desktop app" in line.lower() for line in lines[:handoff])


def test_no_launcher_makes_the_web_service_start_with_windows():
    for path in (RUN_WINDOWS, RUN_MAC):
        text = path.read_text(encoding="utf-8").lower()
        for word in ("startup", "currentversion\\run", "schtasks", "launchagents", "reg add"):
            assert word not in text, (path.name, word)


def test_run_windows_keeps_crlf_line_endings():
    data = RUN_WINDOWS.read_bytes()
    assert data.count(b"\n") == data.count(b"\r\n") > 0
