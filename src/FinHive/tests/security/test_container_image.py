"""Lane DEMO-CLOUD, slice 1 (H1 threat T4, lane H2's Dockerfile): the hosted API image.

The Dockerfile and `.dockerignore` are read as text: no Docker daemon is needed. Each test names one
rule of the brief. `docker build` and `trivy` are run by hand and reported, not here.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"


def _instructions() -> list[tuple[str, str]]:
    """(INSTRUCTION, arguments) per logical line: comments dropped, `\\` continuations joined."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    joined = re.sub(r"\\\n", " ", text)
    out = []
    for line in joined.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        keyword, _, rest = line.partition(" ")
        out.append((keyword.upper(), rest.strip()))
    return out


def _all(keyword: str) -> list[str]:
    return [rest for key, rest in _instructions() if key == keyword]


def _ignore_patterns() -> list[str]:
    return [
        line.strip()
        for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]


def test_the_base_image_is_slim_python_pinned_by_digest():
    (base,) = _all("FROM")
    assert re.fullmatch(r"python:3\.1[123]-slim[\w.-]*@sha256:[0-9a-f]{64}", base), base


def test_the_image_runs_as_a_non_root_user():
    users = _all("USER")
    assert users, "no USER: the image would run as root"
    assert users[-1].split(":")[0] not in {"root", "0"}
    assert any("useradd" in run or "adduser" in run for run in _all("RUN"))


def test_dependencies_come_from_the_apps_requirements_file_and_leave_out_test_tools():
    runs = "\n".join(_all("RUN"))
    assert "pip install -r" in runs
    copies = " ".join(_all("COPY"))
    assert "requirements.txt" in copies
    assert re.search(r"grep -viE '\^pytest'", runs), "the API image must not install test tools"


def test_it_listens_on_the_port_cloud_run_gives_and_runs_one_worker():
    env = " ".join(_all("ENV"))
    assert "PORT=" in env
    (cmd,) = _all("CMD")
    assert "finhive_app.hosted_service" in cmd
    assert "workers" not in cmd.lower()  # one process: the single-instance slot allows no second
    import finhive_app.hosted_service as hosted_service

    assert hosted_service.port_from({"PORT": "9090"}) == 9090  # $PORT wins


def test_x_forwarded_for_cannot_pick_the_rate_limit_bucket(monkeypatch):
    """Review S3: no proxy header may be trusted by the server itself. The command never says
    `--forwarded-allow-ips` or `--proxy-headers`; if it ever uses the uvicorn command line it must
    say `--no-proxy-headers`; and the server `hosted_service.serve` starts has proxy_headers off."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "--forwarded-allow-ips" not in text and "forwarded_allow_ips" not in text.lower()
    assert "--proxy-headers" not in text
    (cmd,) = _all("CMD")
    if "uvicorn" in cmd:
        assert "--no-proxy-headers" in cmd
    import finhive_app.hosted_service as hosted_service
    import uvicorn

    made: list[uvicorn.Config] = []

    class FakeServer:
        def __init__(self, config):
            made.append(config)

        def run(self):
            pass

    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    hosted_service.serve(object(), 8123)
    (config,) = made
    assert config.proxy_headers is False
    assert (config.host, config.port, config.workers) == ("0.0.0.0", 8123, 1)  # noqa: S104


def test_the_database_ca_file_is_mounted_at_run_time_and_never_copied_into_the_image():
    """Lane TLS: `sslmode=verify-full` needs the CA file. The image names where it is mounted
    (a Cloud Run secret volume) and holds no certificate, key or other `.crt`/`.pem` file."""
    env = " ".join(_all("ENV"))
    paths = re.findall(r"FINHIVE_DATABASE_CA_FILE=(\S+)", env)
    assert len(paths) == 1, "the Dockerfile must set FINHIVE_DATABASE_CA_FILE once"
    (path,) = paths
    assert path.startswith("/secrets/"), path  # a mount outside /app and the data folder
    copies = " ".join(_all("COPY"))
    assert not re.search(r"\.(crt|pem|cer|key)\b", copies), copies
    assert "ca.crt" not in copies and "/secrets" not in copies
    for pattern in ("**/*.pem", "**/*.key"):
        assert pattern in _ignore_patterns(), f"{pattern} must stay out of the build context"
    import finhive_app.config as app_config

    assert app_config.DATABASE_CA_FILE_ENV == "FINHIVE_DATABASE_CA_FILE"


def test_the_health_check_is_a_route_that_exists_today():
    (health,) = _all("HEALTHCHECK")
    assert "/api/admin/health" in health
    from fastapi.testclient import TestClient
    from finhive_app.api.app import create_app

    answer = TestClient(create_app()).get("/api/admin/health")
    assert answer.status_code == 200 and answer.json()["status"] == "ok"


def test_dockerignore_keeps_secrets_ledgers_history_and_dependencies_out():
    patterns = set(_ignore_patterns())

    def has(*names: str) -> bool:
        return any(
            name in patterns or f"/{name}" in patterns or f"**/{name}" in patterns for name in names
        )

    assert has(".env") and has(".env.*"), "no .env*"
    assert has("data") and "src/FinHive/data" in patterns, "no data/"
    assert has("*.db"), "no *.db"
    assert has("*.key"), "no *.key"
    assert has(".git"), "no .git"
    assert has("node_modules"), "no node_modules"
    assert has(".venv") and has("venv") and has("*-venv"), "no virtual environments"
    assert has("output"), "no output/"


def test_nothing_is_copied_wholesale_and_no_copied_path_is_ignored():
    for source in _all("COPY"):
        parts = re.findall(r'"([^"]+)"', source) or source.split()
        sources = [p for p in parts[:-1] if not p.startswith("--")]
        assert sources, source
        for path in sources:
            assert path not in {".", "./", "*", "/"}, f"COPY of the whole context: {source}"
            assert not any(
                fnmatch.fnmatch(path, pattern) or path == pattern.rstrip("/")
                for pattern in _ignore_patterns()
            ), f"{path} is both copied and ignored"


def test_no_secret_is_baked_in_by_the_dockerfile():
    for keyword in ("ENV", "ARG"):
        for rest in _all(keyword):
            for name in re.findall(r"([A-Za-z_0-9]+)=", rest) or [rest.split()[0]]:
                assert not re.search(r"KEY|SECRET|PASSWORD|TOKEN|CREDENTIAL", name, re.I), name
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert not re.search(r"COPY[^\n]*(\.env|\.key|\.db|data/)", text)


def test_what_the_dockerfile_copies_holds_no_secret_or_ledger_file():
    copied = [
        ROOT / "finhive",
        ROOT / "src" / "FinHive" / "finhive_app",
    ]
    bad = []
    for folder in copied:
        for path in folder.rglob("*"):
            if "__pycache__" in path.parts or not path.is_file():
                continue
            if fnmatch.fnmatch(path.name, "*.db") or fnmatch.fnmatch(path.name, "*.key"):
                bad.append(str(path.relative_to(ROOT)))
            if path.name.startswith(".env"):
                bad.append(str(path.relative_to(ROOT)))
    assert bad == []


def test_cloud_build_uploads_only_what_dockerignore_allows():
    """`gcloud builds submit` uploads by .gcloudignore; without one it uses .gitignore."""
    text = (ROOT / ".gcloudignore").read_text(encoding="utf-8")
    assert "#!include:.dockerignore" in text.splitlines()


def _gcloud_ignored(tmp_path: Path, paths: list[str]) -> list[str]:
    """The paths `gcloud builds submit` would leave out of the upload.

    gcloud reads .gcloudignore with gitignore rules, where a bare name (`api`) matches at ANY depth,
    unlike .dockerignore, where it matches only at the root. `git check-ignore` applies the same
    gitignore rules; it runs in an empty repository so FinHive's own .gitignore plays no part.
    """
    import shutil
    import subprocess

    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed: the gitignore-rules check needs it")
    patterns: list[str] = []
    for line in (ROOT / ".gcloudignore").read_text(encoding="utf-8").splitlines():
        if line.startswith("#!include:"):
            included = ROOT / line.split(":", 1)[1].strip()
            patterns += included.read_text(encoding="utf-8").splitlines()
        else:
            patterns.append(line)
    excludes = tmp_path / "excludes"
    excludes.write_text("\n".join(patterns) + "\n", encoding="utf-8", newline="\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run([git, "init", "-q", str(repo)], check=True)  # noqa: S603 - git, fixed args
    command = [git, "-C", str(repo), "-c", f"core.excludesFile={excludes}"]
    # Bytes, not text: Windows text mode would turn each "\n" into "\r\n", and git would read
    # `data/finhive.db\r`, a path no pattern matches (PR #160 Windows run).
    result = subprocess.run(  # noqa: S603 - git, fixed args, paths on stdin
        [*command, "check-ignore", "--no-index", "--stdin"],
        input=("\n".join(paths) + "\n").encode("utf-8"),
        capture_output=True,
        check=False,
    )
    return [line for line in result.stdout.decode("utf-8").splitlines() if line]


def test_cloud_build_uploads_every_file_the_dockerfile_copies(tmp_path):
    """Deploy 2026-12-17: `api` in the ignore list dropped finhive_app/api from the Cloud Build
    upload (ModuleNotFoundError at start), while a local `docker build` kept it."""
    copied = [
        "pyproject.toml",
        "src/FinHive/requirements.txt",
        *(
            str(path.relative_to(ROOT))
            for base in (ROOT / "finhive", ROOT / "src" / "FinHive" / "finhive_app")
            for path in base.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and not path.name.startswith(".git")  # git metadata, not needed at run time
        ),
    ]
    assert _gcloud_ignored(tmp_path, copied) == []


def test_cloud_build_upload_still_leaves_out_secrets_and_ledgers(tmp_path):
    secret_paths = [
        ".env",
        "src/FinHive/.env",
        "data/finhive.db",
        "src/FinHive/data/finhive.db",
        "src/FinHive/data/encryption/master_key.key",
        "output/notes.md",
        "web/package.json",
        "tests/unit/test_x.py",
    ]
    assert sorted(_gcloud_ignored(tmp_path, secret_paths)) == sorted(secret_paths)


def test_a_file_nobody_thought_of_is_not_uploaded(tmp_path):
    """The build takes the working folder, not the commit. A client's sheet, a cloud key or a note
    that lies in the clone must stay on the Mac, whatever its name."""
    strays = [
        "client list.xlsx",
        "service-account.json",
        "notes/pans.csv",
        "src/FinHive/ledger-export.csv",
        "src/FinHive/backup/finhive-2026.zip",
        "src/client.csv",
        ".dev.vars",
        "finhive/secret.pem",
        "src/FinHive/finhive_app/.env",
        "src/FinHive/finhive_app/data.db",
    ]
    assert sorted(_gcloud_ignored(tmp_path, strays)) == sorted(strays)


def test_the_app_is_compiled_in_the_image_and_its_data_folder_is_private():
    """The app runs as a user who cannot write to /app and with no bytecode writing, so without
    this every cold start compiles all of it again. The data folder holds the sign-in key."""
    runs = "\n".join(_all("RUN"))
    assert re.search(r"python -m compileall [^\n]*\bfinhive_app\b", runs)
    assert re.search(r"chmod 700 /tmp/finhive-data", runs)


def test_the_upload_check_gives_git_the_same_paths_on_windows(tmp_path, monkeypatch):
    """PR #160 Windows run: text-mode stdin there writes each "\n" as "\r\n", so git read
    `data/finhive.db\r`, matched no pattern, and the check reported secrets as uploaded. The fake
    below does what Windows does to a text-mode `input`, on every platform (lane rule 19)."""
    import subprocess

    real_run = subprocess.run

    def windows_text_mode(args, *rest, **kwargs):
        if kwargs.get("text") and isinstance(kwargs.get("input"), str):
            kwargs["input"] = kwargs["input"].replace("\n", "\r\n")
        return real_run(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "run", windows_text_mode)
    paths = [".env", "data/finhive.db", "output/notes.md"]
    assert sorted(_gcloud_ignored(tmp_path, paths)) == sorted(paths)


@pytest.mark.parametrize("name", ["Dockerfile", ".dockerignore", ".gcloudignore"])
def test_the_files_exist_at_the_build_context_root(name):
    assert (ROOT / name).is_file()
