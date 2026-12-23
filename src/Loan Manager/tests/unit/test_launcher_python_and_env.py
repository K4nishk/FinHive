"""Wave 2b, lane C: the launchers' one Python range (3.11 to 3.13, decisions Q24 and Q25)
and the Mac launcher's `.env` loading (Q23).

`run_mac.sh` is run for real, with stub interpreters that report a chosen version and a
stub `python` that records what it is asked to run, in the style of
`tests/api/test_api_launchers.py`. The Windows launcher cannot run on this machine, so its
Python probes are lifted out of the file and run against a fake `sys` (the real run is the
desktop-nightly job on Windows). No test reads or writes a real `.env`: each makes its own.
"""
from __future__ import annotations

import builtins
import re
import shutil
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = APP_DIR.parents[1]
RUN_MAC = APP_DIR / "run_mac.sh"
RUN_WINDOWS = APP_DIR / "run_windows.bat"
RUN_LOCAL_MAC = REPO_ROOT / "run_local_mac.sh"
RUN_LOCAL_WINDOWS = REPO_ROOT / "run_local_windows.bat"

# Records every call as `name|arguments`; plays just enough of python and venv. Its version
# is the first line of `<its own file name>.version` beside it (default 3.13). A `-c` probe
# that calls sys.exit answers by the range, as the real interpreter would.
STUB = """#!/bin/bash
name="$(basename "$0")"
echo "$name|$*" >> "$STUB_LOG"
version=3.13
[ -f "$0.version" ] && version="$(cat "$0.version")"
case "$1" in
  -c)
    case "$2" in
      *sys.exit*)
        case "$version" in 3.11|3.12|3.13) exit 0 ;; *) exit 1 ;; esac ;;
      *) echo "$version" ;;
    esac ;;
  -m)
    if [ "$2" = "venv" ]; then
      mkdir -p "$3/bin"
      printf 'export PATH="%s/bin:$PATH"\\n' "$3" > "$3/bin/activate"
      cp "$0" "$3/bin/python"
      printf '#!/bin/bash\\nexit 0\\n' > "$3/bin/pip"
      chmod +x "$3/bin/python" "$3/bin/pip"
    elif [ "$2" = "loan_manager.web_service" ]; then
      env | grep '^T_' | sort > "$STUB_ENV"
    fi ;;
  --version) echo "Python $version" ;;
esac
exit 0
"""


class Launcher:
    def __init__(self, tmp_path: Path, pythons: dict[str, str]) -> None:
        self.tmp_path = tmp_path
        self.repo = tmp_path / "repo"
        self.app = self.repo / "src" / "Loan Manager"
        self.app.mkdir(parents=True)
        shutil.copy(RUN_MAC, self.app / "run_mac.sh")
        (self.app / "requirements.txt").write_text("")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name, version in pythons.items():
            stub = bin_dir / name
            stub.write_text(STUB)
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
            (bin_dir / f"{name}.version").write_text(version)
        self.log = tmp_path / "calls.log"
        self.log.write_text("")
        self.stub_env = tmp_path / "env.out"
        self.env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "STUB_LOG": str(self.log),
            "STUB_ENV": str(self.stub_env),
        }

    def run(self, *args: str, extra_env: dict[str, str] | None = None):
        return subprocess.run(  # noqa: S603
            ["bash", str(self.app / "run_mac.sh"), *args],  # noqa: S607
            cwd=self.tmp_path,
            env={**self.env, **(extra_env or {})},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self) -> list[tuple[str, str]]:
        return [tuple(line.split("|", 1)) for line in self.log.read_text().splitlines()]  # type: ignore[misc]

    def interpreter_used(self) -> str:
        """The name of the interpreter that created the venv."""
        (name,) = [n for n, argv in self.calls() if argv.startswith("-m venv")]
        return name

    def launched_env(self) -> dict[str, str]:
        pairs = (line.split("=", 1) for line in self.stub_env.read_text().splitlines())
        return {k: v for k, v in pairs}


@pytest.fixture
def launcher(tmp_path):
    if sys.platform == "win32":
        pytest.skip("run_mac.sh is a bash script for macOS and Linux")

    def make(**pythons: str) -> Launcher:
        return Launcher(tmp_path, pythons or {"python3.13": "3.13"})

    return make


# ---- the Python range ------------------------------------------------------------------------


def test_run_mac_prefers_313_then_312_then_311(launcher):
    everything = launcher(**{"python3.11": "3.11", "python3.12": "3.12", "python3.13": "3.13"})
    assert everything.run().returncode == 0
    assert everything.interpreter_used() == "python3.13"


@pytest.mark.parametrize("present", ["python3.12", "python3.11"])
def test_run_mac_falls_back_down_the_range(tmp_path, present):
    if sys.platform == "win32":
        pytest.skip("bash only")
    names = {"python3.12": "3.12", "python3.11": "3.11"}
    box = Launcher(tmp_path, {n: v for n, v in names.items() if n <= present})
    assert box.run().returncode == 0
    assert box.interpreter_used() == present


def test_run_mac_uses_a_bare_python3_only_when_its_version_is_in_range(tmp_path):
    if sys.platform == "win32":
        pytest.skip("bash only")
    box = Launcher(tmp_path, {"python3": "3.12"})

    assert box.run().returncode == 0
    assert box.interpreter_used() == "python3"


@pytest.mark.parametrize(
    "pythons",
    [
        {"python3.14": "3.14"},
        {"python3.10": "3.10"},
        {"python3": "3.14"},
        {"python3": "3.10"},
        {"python3.14": "3.14", "python3.10": "3.10", "python3": "3.14"},
    ],
    ids=["only-3.14", "only-3.10", "python3-is-3.14", "python3-is-3.10", "all-out-of-range"],
)
def test_run_mac_refuses_a_python_outside_the_range_and_says_why(tmp_path, pythons):
    if sys.platform == "win32":
        pytest.skip("bash only")
    box = Launcher(tmp_path, pythons)

    done = box.run()

    assert done.returncode == 1
    assert "Python 3.11 to 3.13 is required" in done.stdout
    assert "3.13 (recommended)" in done.stdout
    assert "outside the supported range" in done.stdout
    assert not [argv for _, argv in box.calls() if argv.startswith("-m venv")]  # made nothing


def test_run_mac_never_tries_314_or_310_even_when_they_are_the_only_ones_named(tmp_path):
    if sys.platform == "win32":
        pytest.skip("bash only")
    box = Launcher(tmp_path, {"python3.14": "3.13", "python3.10": "3.13"})  # lying names

    done = box.run()

    assert done.returncode == 1
    assert box.calls() == []  # neither name was ever run


def test_run_mac_recreates_a_venv_whose_python_is_outside_the_range(tmp_path):
    if sys.platform == "win32":
        pytest.skip("bash only")
    box = Launcher(tmp_path, {"python3.13": "3.13"})
    old = box.app / ".venv" / "bin"
    old.mkdir(parents=True)
    (old / "activate").write_text("")
    shutil.copy(tmp_path / "bin" / "python3.13", old / "python")
    (old / "python").chmod(0o755)
    (old / "python.version").write_text("3.14")  # what the old launcher made

    done = box.run()

    assert done.returncode == 0
    assert "Recreating it" in done.stdout
    assert box.interpreter_used() == "python3.13"


def test_run_mac_keeps_a_venv_that_is_in_range(tmp_path):
    if sys.platform == "win32":
        pytest.skip("bash only")
    box = Launcher(tmp_path, {"python3.13": "3.13"})
    old = box.app / ".venv" / "bin"
    old.mkdir(parents=True)
    (old / "activate").write_text(f'export PATH="{old}:$PATH"\n')
    shutil.copy(tmp_path / "bin" / "python3.13", old / "python")
    (old / "python").chmod(0o755)
    (old / "python.version").write_text("3.12")
    (old / "pip").write_text("#!/bin/bash\nexit 0\n")
    (old / "pip").chmod(0o755)

    done = box.run()

    assert done.returncode == 0 and "Recreating" not in done.stdout
    assert not [argv for _, argv in box.calls() if argv.startswith("-m venv")]


# ---- the Windows launcher: its probes, run against a fake sys -----------------------------------


def _probes(path: Path) -> list[str]:
    text = path.read_text()
    probes = re.findall(r'-c "(import sys; sys\.exit\([^"]*\))"', text)
    assert probes, f"no version probe found in {path.name}"
    return probes


def _probe_exit(probe: str, version: tuple[int, int]) -> int:
    fake = types.SimpleNamespace(version_info=(*version, 0, "final", 0))

    def fake_exit(code: int) -> None:
        raise SystemExit(code)

    fake.exit = fake_exit
    real_import = builtins.__import__

    def import_(name, *a, **k):
        return fake if name == "sys" else real_import(name, *a, **k)

    scope = {"__builtins__": {**vars(builtins), "__import__": import_}}
    try:
        exec(probe, scope)  # noqa: S102 - our own launcher's one-line probe
    except SystemExit as stop:
        return int(stop.code)
    raise AssertionError("the probe never exited")


@pytest.mark.parametrize("path", [RUN_WINDOWS, RUN_LOCAL_WINDOWS], ids=lambda p: p.name)
@pytest.mark.parametrize(
    "version, accepted",
    [((3, 10), False), ((3, 11), True), ((3, 12), True), ((3, 13), True), ((3, 14), False)],
)
def test_the_windows_probes_accept_only_311_to_313(path, version, accepted):
    for probe in _probes(path):
        assert (_probe_exit(probe, version) == 0) is accepted, probe


@pytest.mark.parametrize("path", [RUN_WINDOWS, RUN_LOCAL_WINDOWS], ids=lambda p: p.name)
def test_the_windows_candidates_run_313_312_311_then_py3_and_python(path):
    text = path.read_text()

    assert '"py -3.13" "py -3.12" "py -3.11" "py -3" "python"' in text
    assert "py -3.14" not in text and "py -3.10" not in text


@pytest.mark.parametrize("path", [RUN_WINDOWS, RUN_LOCAL_WINDOWS], ids=lambda p: p.name)
def test_the_windows_message_names_the_range_and_recommends_313(path):
    text = path.read_text()

    assert "ERROR: Python 3.11 to 3.13 is required" in text
    assert "Install Python 3.13, the recommended version" in text
    assert "3.10" not in text


# ---- the other launchers say the same -----------------------------------------------------------


def test_run_local_mac_uses_the_same_range():
    text = RUN_LOCAL_MAC.read_text()

    assert "for cmd in python3.13 python3.12 python3.11 python3 python" in text
    assert "python3.14" not in text and "python3.10" not in text
    assert "Python 3.11 to 3.13 is required" in text


def test_no_launcher_still_mentions_the_old_floor_or_prefers_314():
    for path in (RUN_MAC, RUN_WINDOWS, RUN_LOCAL_MAC, RUN_LOCAL_WINDOWS):
        text = path.read_text()
        assert "3.10" not in text, path.name
        assert "python3.14" not in text and "py -3.14" not in text, path.name


# ---- the Mac .env (Q23) --------------------------------------------------------------------------

SECRET = "sk-or-v1-not-a-real-key-0123456789"  # noqa: S105 - a made-up value, never a key


def _env(box: Launcher, text: str) -> None:
    (box.app / ".env").write_bytes(text.encode())


def test_run_mac_loads_key_value_lines_and_skips_comments_and_blank_lines(launcher):
    box = launcher()
    _env(
        box,
        f"# a comment\n\nT_KEY={SECRET}\n   # an indented comment\nT_OTHER=two words here\n"
        "T_EQ=a=b=c\n",
    )

    done = box.run()

    assert done.returncode == 0
    assert box.launched_env() == {
        "T_KEY": SECRET,
        "T_OTHER": "two words here",
        "T_EQ": "a=b=c",  # everything after the first "=" is the value
    }
    assert "Loaded 3 setting(s) from .env" in done.stdout


def test_run_mac_never_prints_a_value(launcher):
    box = launcher()
    _env(box, f"T_KEY={SECRET}\nT_BAD {SECRET}\nnot a line {SECRET}\n")

    done = box.run()

    assert SECRET not in done.stdout and SECRET not in done.stderr
    assert "Loaded 1 setting(s) from .env" in done.stdout
    assert "2 line(s) in .env are not KEY=VALUE and were skipped" in done.stdout


def test_a_variable_that_is_already_set_wins(launcher):
    box = launcher()
    _env(box, "T_KEY=from-the-file\nT_NEW=also-from-the-file\n")

    done = box.run(extra_env={"T_KEY": "from-the-environment"})

    assert box.launched_env() == {"T_KEY": "from-the-environment", "T_NEW": "also-from-the-file"}
    assert "Loaded 1 setting(s) from .env" in done.stdout  # only the one it actually set


def test_a_file_that_sets_nothing_new_says_so_and_a_missing_file_says_nothing(launcher):
    box = launcher()
    _env(box, "T_KEY=file\n")
    done = box.run(extra_env={"T_KEY": "env"})
    assert "Note: .env found, but it set no new variables." in done.stdout

    (box.app / ".env").unlink()
    quiet = box.run()
    assert ".env" not in quiet.stdout


def test_a_command_substitution_in_the_file_is_text_and_never_runs(launcher, tmp_path):
    box = launcher()
    marker = tmp_path / "ran-substitution"
    marker2 = tmp_path / "ran-backticks"
    marker3 = tmp_path / "ran-semicolon"
    marker4 = tmp_path / "ran-source"
    _env(
        box,
        f"T_SUB=$(touch {marker})\n"
        f"T_TICKS=`touch {marker2}`\n"
        f"T_SEMI=x; touch {marker3}\n"
        f"touch {marker4}\n"
        f"T_VAR=$HOME and ${{HOME}}\n",
    )

    done = box.run()

    assert done.returncode == 0
    for ran in (marker, marker2, marker3, marker4):
        assert not ran.exists(), f"code in the .env file ran: {ran.name}"
    seen = box.launched_env()
    assert seen["T_SUB"] == f"$(touch {marker})"  # the text, character for character
    assert seen["T_TICKS"] == f"`touch {marker2}`"
    assert seen["T_SEMI"] == f"x; touch {marker3}"
    assert seen["T_VAR"] == "$HOME and ${HOME}"  # not expanded either


def test_a_crlf_file_loads_without_carriage_returns_in_the_values(launcher):
    box = launcher()
    _env(box, "T_KEY=abc\r\n# comment\r\nT_TWO=def\r\n")

    box.run()

    assert box.launched_env() == {"T_KEY": "abc", "T_TWO": "def"}


def test_a_last_line_with_no_newline_still_loads(launcher):
    box = launcher()
    _env(box, "T_KEY=abc")

    box.run()

    assert box.launched_env() == {"T_KEY": "abc"}


def test_the_launcher_reads_the_env_file_it_never_sources_or_evals_it():
    text = RUN_MAC.read_text()

    assert "eval " not in text and "eval(" not in text
    for line in text.splitlines():
        code = line.split("#", 1)[0]
        if ".env" in code and "ops/.env.local" not in code:
            assert not re.match(r"\s*(source|\.)\s", code), line
    assert 'done < "$ENV_FILE"' in text
