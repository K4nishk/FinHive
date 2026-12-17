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


def test_dependencies_come_from_the_apps_requirements_file_and_leave_out_qt():
    runs = "\n".join(_all("RUN"))
    assert "pip install -r" in runs
    copies = " ".join(_all("COPY"))
    assert "requirements.txt" in copies
    assert re.search(r"grep -viE '\^\(PySide6", runs), "the API image must not install Qt"


def test_it_listens_on_the_port_cloud_run_gives_and_runs_one_worker():
    env = " ".join(_all("ENV"))
    assert "PORT=" in env
    (cmd,) = _all("CMD")
    assert "loan_manager.hosted_service" in cmd
    assert "workers" not in cmd.lower()  # one process: the single-instance slot allows no second
    import loan_manager.hosted_service as hosted_service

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
    import loan_manager.hosted_service as hosted_service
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


def test_the_health_check_is_a_route_that_exists_today():
    (health,) = _all("HEALTHCHECK")
    assert "/api/admin/health" in health
    from fastapi.testclient import TestClient
    from loan_manager.api.app import create_app

    answer = TestClient(create_app()).get("/api/admin/health")
    assert answer.status_code == 200 and answer.json()["status"] == "ok"


def test_dockerignore_keeps_secrets_ledgers_history_and_dependencies_out():
    patterns = set(_ignore_patterns())

    def has(*names: str) -> bool:
        return any(name in patterns or f"**/{name}" in patterns for name in names)

    assert has(".env") and has(".env.*"), "no .env*"
    assert has("data") and "src/Loan Manager/data" in patterns, "no data/"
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
        ROOT / "src" / "Loan Manager" / "loan_manager",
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
    """`gcloud builds submit` reads .gcloudignore for the upload; without one it reads .gitignore."""
    text = (ROOT / ".gcloudignore").read_text(encoding="utf-8")
    assert "#!include:.dockerignore" in text.splitlines()


@pytest.mark.parametrize("name", ["Dockerfile", ".dockerignore", ".gcloudignore"])
def test_the_files_exist_at_the_build_context_root(name):
    assert (ROOT / name).is_file()
