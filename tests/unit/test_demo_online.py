"""`ops/demo_online.sh`: what the owner runs to put the demo online (Windows playbook, Part 8B).

The real script runs with stand-ins for gcloud, npx, npm, curl and git first on PATH. They write
each call to a file and answer from a small table, so nothing leaves this computer and no account is
used.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops" / "demo_online.sh"
BASH = "/bin/bash"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the script runs in Terminal on the owner's Mac"
)

COMMIT = "abcdef0123456789abcdef0123456789abcdef01"
IMAGE = "asia-south1-docker.pkg.dev/finhive-staging/finhive/finhive-api:demo-"
API = "https://finhive-api-1234.asia-south1.run.app"
PAGES = "https://finhive-demo.pages.dev"
SECRET = "the-secret-value-nobody-may-see"  # noqa: S105 - a made-up value

STAND_IN = r"""
import json, os, pathlib, sys
home = pathlib.Path(os.environ["STAND_IN_HOME"])
line = " ".join([pathlib.Path(sys.argv[1]).name, *sys.argv[2:]])
with open(home / "calls", "a") as calls:
    calls.write(line.replace("\n", " ") + "\n")
for part, code, text in json.loads((home / "answers").read_text()):
    if part in line:
        sys.stdout.write(text)
        sys.exit(code)
"""

HEADERS = (
    "HTTP/2 200\r\nContent-Security-Policy: x\r\nStrict-Transport-Security: x\r\n"
    "X-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n"
)
HEALTH = '{"status":"ok","version":"0.1.0"}'
UPLOAD = [
    "Dockerfile",
    "pyproject.toml",
    "finhive/__init__.py",
    "src/FinHive/requirements.txt",
    "src/FinHive/finhive_app/api/app.py",
]
REVISIONS = (
    f"api-4,True,{IMAGE}abcdef012345\n"
    f"api-3,True,{IMAGE}abcdef012345\n"  # `warm on` made api-4: the same version
    f"api-2,False,{IMAGE}broken\n"
    f"api-1,True,{IMAGE}good\n"
)
# (a part of the command, exit code, output): the first that fits answers; else success, no output.
GOOD = {
    "auth list": (0, "owner@example.test\n"),
    "projects describe finhive-staging --format=value(projectNumber)": (0, "1234\n"),
    "billing projects describe": (0, "True\n"),
    "secrets versions describe": (0, "enabled\n"),
    "secrets versions access": (0, SECRET),
    "env[].name": (0, "FINHIVE_HOSTED;FINHIVE_DEMO_EPHEMERAL\n"),
    "status.traffic[0].revisionName": (0, "api-4\n"),
    "status.latestReadyRevisionName": (0, "api-4\n"),
    "revisions list": (0, REVISIONS),
    "revisions describe api-4": (0, f"{IMAGE}{COMMIT[:12]}\n"),
    "whoami": (0, "You are logged in with an OAuth Token.\n"),
    "list-files-for-upload": (0, "\n".join(UPLOAD) + "\n"),
    "rev-parse HEAD": (0, COMMIT + "\n"),
    f"{API}/api/admin/health": (0, HEALTH),
    f"{API}/api/auth/setup": (0, '{"code":"direct_call_refused"} 403'),
    f"{PAGES}/api/admin/health": (0, HEALTH),
    f"{PAGES}/api/auth/setup": (0, '{"needed":false} 200'),
    f"-I {PAGES}/assets/index-A1.js": (0, "HTTP/2 200\r\ncontent-type: application/javascript\r\n"),
    f"-I {PAGES}/": (0, HEADERS),
    f"{PAGES}/version.txt": (0, COMMIT + "\n"),
    f"{PAGES}/": (0, '<div id="root"></div><script src="/assets/index-A1.js"></script>'),
}
CHANGES = (
    "gcloud builds submit",
    "gcloud run deploy",
    "update-traffic",
    "services update ",
    "pages deploy",
)


class Demo:
    def __init__(self, tmp: Path) -> None:
        self.home = tmp / "stand-in"
        self.repo = tmp / "a clone"  # a folder name with a space
        bin_ = self.home / "bin"
        bin_.mkdir(parents=True)
        (self.repo / "ops").mkdir(parents=True)
        (self.repo / "web" / "dist").mkdir(parents=True)
        self.script = shutil.copy(SCRIPT, self.repo / "ops")
        (self.home / "stand_in.py").write_text(STAND_IN, encoding="utf-8")
        for name in ("gcloud", "npx", "npm", "curl", "git", "node"):
            shim = bin_ / name
            shim.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" -I -S "{self.home}/stand_in.py" "$0" "$@"\n',
                encoding="utf-8",
            )
            shim.chmod(0o755)

    def run(self, *args: str, typed: str = "", env: dict | None = None, change: dict | None = None):
        """(exit code, everything it printed). `change`: rows that go before those of GOOD."""
        table = change or {}
        rows = [(k, *v) for k, v in table.items()]
        rows += [(k, *v) for k, v in GOOD.items() if k not in table]
        (self.home / "answers").write_text(json.dumps(rows), encoding="utf-8")
        (self.home / "calls").write_text("", encoding="utf-8")
        done = subprocess.run(  # noqa: S603 - our own script, fixed arguments
            [BASH, str(self.script), *args],
            input=typed,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={
                "PATH": f"{self.home / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin",
                "HOME": str(self.home),
                "STAND_IN_HOME": str(self.home),
                "DEMO_WAIT_SECONDS": "0",
                **(env or {}),
            },
        )
        said = done.stdout + done.stderr
        assert SECRET not in said
        assert "secrets versions access" not in "\n".join(self.calls)
        return done.returncode, said

    @property
    def calls(self) -> list[str]:
        return (self.home / "calls").read_text(encoding="utf-8").splitlines()

    @property
    def changes(self) -> list[str]:
        return [c for c in self.calls if any(part in c for part in CHANGES)]


@pytest.fixture
def demo(tmp_path) -> Demo:
    return Demo(tmp_path)


def test_check_passes_and_changes_nothing(demo):
    code, said = demo.run("check")
    assert code == 0, said
    assert "FAULT" not in said and "Ready" in said
    assert demo.changes == []


@pytest.mark.parametrize(
    ("part", "answer", "expected"),
    [
        ("auth list", (0, ""), "gcloud auth login"),
        ("billing projects describe", (0, "False\n"), "billing"),
        ("latest --secret FINHIVE_PROXY_KEY", (1, ""), "FINHIVE_PROXY_KEY"),
        ("latest --secret FINHIVE_DEMO_PASSWORD", (0, "disabled\n"), "FINHIVE_DEMO_PASSWORD"),
        ("service-accounts describe", (1, ""), "finhive-demo"),
        ("env[].name", (0, "FINHIVE_HOSTED;FINHIVE_GO_LIVE\n"), "real data"),
        ("whoami", (0, "You are not authenticated. Please run `wrangler login`."), "wrangler"),
        ("status --porcelain", (0, "?? notes.txt\n"), "not in a commit"),
        ("merge-base --is-ancestor 2df3e90", (1, ""), "2df3e90"),
        ("list-files-for-upload", (0, "\n".join([*UPLOAD, "x/.env"])), "x/.env"),
        ("list-files-for-upload", (0, "\n".join([*UPLOAD, "a b/clients.xlsx"])), "clients.xlsx"),
        ("list-files-for-upload", (0, "\n".join(UPLOAD[1:])), "Dockerfile"),
        ("list-files-for-upload", (1, ""), "cannot list"),
    ],
)
def test_each_fault_of_the_check_is_named_and_stops_a_deploy(demo, part, answer, expected):
    code, said = demo.run("deploy", typed="yes\n", change={part: answer})
    assert code == 1 and "FAULT" in said and expected in said
    assert demo.changes == []


@pytest.mark.parametrize("typed", ["", "\n", "no\n", "y\n", "YES please\n"])
def test_deploy_changes_nothing_without_a_typed_yes(demo, typed):
    code, said = demo.run("deploy", typed=typed)
    assert code == 1 and "nothing was changed" in said
    assert demo.changes == []


def test_deploy_does_the_server_then_the_page_then_verifies(demo):
    code, said = demo.run("deploy", typed="yes\n")
    assert code == 0, said
    order = [next(part for part in CHANGES if part in call) for call in demo.changes]
    assert order == ["gcloud builds submit", "gcloud run deploy", "update-traffic", "pages deploy"]
    build = next(i for i, c in enumerate(demo.calls) if c == "npm run build")
    assert build < demo.calls.index(demo.changes[0])  # a page that does not build changes nothing
    server = demo.changes[1]
    assert f"--image {IMAGE}{COMMIT[:12]}" in server
    for setting in (
        "FINHIVE_HOSTED=1",
        "FINHIVE_DEMO_EPHEMERAL=1",
        "FINHIVE_REQUEST_TIMEOUT_SECONDS=50",  # below Cloud Run's 60, so the app answers first
        f"FINHIVE_ALLOWED_HOSTS={API.removeprefix('https://')}",
        f"FINHIVE_PUBLIC_ORIGIN={PAGES}",
        "FINHIVE_PROXY_KEY=FINHIVE_PROXY_KEY:latest",  # a name, never a value
        "--max-instances 1",
    ):
        assert setting in server
    assert "FINHIVE_ASK_ENABLED" not in server and "FINHIVE_GO_LIVE" not in server
    assert (demo.repo / "web/dist/version.txt").read_text().strip() == COMMIT
    assert "All is right" in said


@pytest.mark.parametrize(
    ("part", "last_change"),
    [
        ("npm ci", None),
        ("npm run build", None),
        ("builds submit", "gcloud builds submit"),
        ("run deploy", "gcloud run deploy"),
        ("update-traffic", "update-traffic"),
        (f"{API}/api/admin/health", "update-traffic"),
        ("pages deploy", "pages deploy"),
    ],
)
def test_deploy_stops_at_the_first_failure(demo, part, last_change):
    code, said = demo.run("deploy", typed="yes\n", change={part: (1, "")})
    assert code == 1 and "STOPPED" in said
    if last_change is None:
        assert demo.changes == []
    else:
        assert last_change in demo.changes[-1]


def test_verify_passes_and_changes_nothing(demo):
    code, said = demo.run("verify")
    assert code == 0, said
    assert demo.changes == []


@pytest.mark.parametrize(
    ("part", "answer", "expected"),
    [
        (f"{API}/api/admin/health", (0, "error"), "server does not answer"),
        (f"{API}/api/auth/setup", (0, '{"needed":false} 200'), "not refused"),
        (f"{PAGES}/api/admin/health", (0, ""), "API_ORIGIN"),
        (f"{PAGES}/api/auth/setup", (0, '{"code":"direct_call_refused"} 403'), "proxy key"),
        (f"-I {PAGES}/", (0, "HTTP/2 200\r\n"), "strict-transport-security"),
        (f"{PAGES}/version.txt", (0, "<!doctype html>"), "another version"),
        (f"-I {PAGES}/assets/index-A1.js", (0, "content-type: text/html"), "sign-in page"),
        ("revisions describe", (0, f"{IMAGE}old\n"), "demo-old"),
    ],
)
def test_verify_names_each_fault(demo, part, answer, expected):
    # The asset's address begins with the page's, so its own row must come first.
    first = {k: v for k, v in GOOD.items() if "assets" in k and k != part}
    code, said = demo.run("verify", change={**first, part: answer})
    assert code == 1
    if expected == "proxy key":
        expected = "FINHIVE_PROXY_KEY must equal"
    assert "FAULT" in said and expected in said


def test_rollback_goes_to_the_last_other_version_that_worked(demo):
    code, said = demo.run("rollback", typed="yes\n")
    assert code == 0, said
    (change,) = demo.changes
    assert "--to-revisions api-1=100" in change  # not api-3 (the same), nor api-2 (never started)
    assert "Rollback to this deployment" in said


def test_rollback_needs_a_yes_and_an_earlier_version(demo):
    code, _ = demo.run("rollback", typed="no\n")
    assert code == 1 and demo.changes == []
    only = {"revisions list": (0, f"api-4,True,{IMAGE}abcdef012345\n")}
    code, said = demo.run("rollback", typed="yes\n", change=only)
    assert code == 1 and "no earlier version" in said and demo.changes == []


@pytest.mark.parametrize(("word", "least"), [("on", "1"), ("off", "0")])
def test_warm_sets_the_least_number_of_servers(demo, word, least):
    code, said = demo.run("warm", word)
    assert code == 0, said
    (change,) = demo.changes
    assert f"--min-instances {least}" in change


def test_warm_refuses_after_a_rollback(demo):
    code, said = demo.run("warm", "on", change={"status.traffic[0].revisionName": (0, "api-1\n")})
    assert code == 1 and "rollback" in said and demo.changes == []


@pytest.mark.parametrize("args", [(), ("help",), ("warm",), ("warm", "maybe"), ("destroy",)])
def test_an_unknown_command_shows_the_usage_and_calls_nothing(demo, args):
    code, said = demo.run(*args)
    assert code == 2 and "ops/demo_online.sh deploy" in said
    assert demo.calls == []


def test_the_project_region_and_page_can_be_changed(demo):
    env = {"PROJECT": "other", "REGION": "europe-west1", "PAGES_NAME": "other-page"}
    changed = {
        "projects describe other --format=value(projectNumber)": (0, "99\n"),
        "admin/health": (0, HEALTH),
    }
    demo.run("deploy", typed="yes\n", env=env, change=changed)
    server = next(c for c in demo.changes if "run deploy" in c)
    assert "--project other" in server and "--region europe-west1" in server
    assert "FINHIVE_ALLOWED_HOSTS=finhive-api-99.europe-west1.run.app" in server
    assert "FINHIVE_PUBLIC_ORIGIN=https://other-page.pages.dev" in server


def test_the_script_never_reads_a_secret_or_turns_on_tracing():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "versions access" not in text and "set -x" not in text
    assert os.access(SCRIPT, os.X_OK)
