"""The fast gate tier (KCH-82) — acceptance is that ci.yml exists, runs the required
gates in cheapest-first order as one job (so a failure stops the job instead of racing
independent jobs), and is budgeted to fail fast. Not a YAML schema check.
"""

from __future__ import annotations

import subprocess
import time
from fnmatch import fnmatch
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

# Order matters: this must match the cheapest-first order asserted below.
GATE_RUN_MARKERS = ["ruff check", "mypy --strict", "prettier --check", "npm run lint"]


def _fast_gates_job() -> dict:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    return workflow["jobs"]["fast-gates"]


def test_ci_workflow_exists() -> None:
    assert WORKFLOW.is_file()


def test_ci_workflow_runs_on_pull_request() -> None:
    text = WORKFLOW.read_text()
    assert "pull_request" in text


def test_ci_workflow_is_budgeted_under_two_minutes() -> None:
    text = WORKFLOW.read_text()
    assert "timeout-minutes: 2" in text


def test_fast_gates_run_cheapest_first_in_one_job() -> None:
    """Issue order: ruff, mypy --strict on domain/calc, prettier, eslint, gitleaks.

    One job with sequential steps (not parallel jobs) so a ruff failure stops the
    job immediately rather than waiting on prettier/eslint/gitleaks to finish too.
    """
    text = WORKFLOW.read_text()
    gates = [
        "ruff check",
        "mypy --strict",
        "prettier --check",
        "npm run lint",
        "uses: gitleaks",
    ]
    positions = [text.index(gate) for gate in gates]
    assert positions == sorted(positions), "gates are not ordered cheapest-first"


def test_mypy_strict_targets_domain_and_calc() -> None:
    text = WORKFLOW.read_text()
    assert "mypy --strict finhive/domain finhive/calc" in text


def test_no_gate_step_swallows_its_own_failure() -> None:
    """A `continue-on-error: true` step would let a cheap gate fail silently and
    let the job carry on to later, more expensive checks -- exactly the loophole
    that makes text-position checks pass even when a gate is toothless.
    """
    job = _fast_gates_job()
    offenders = [
        step.get("name", step.get("uses", "<unnamed>"))
        for step in job["steps"]
        if step.get("continue-on-error")
    ]
    assert not offenders, f"continue-on-error swallows a gate failure in: {offenders}"


def test_lint_failure_stops_the_job_before_later_gates(tmp_path: Path) -> None:
    """Actually run the fast-gate commands, in order, against a deliberately
    broken ruff target and prove the job stops there: later gate commands never
    execute, and the whole thing fails well inside the tier's 30s fail-fast
    budget rather than the full 2-minute job timeout.
    """
    job = _fast_gates_job()
    run_by_marker = {
        marker: step["run"]
        for step in job["steps"]
        if "run" in step
        for marker in GATE_RUN_MARKERS
        if marker in step["run"]
    }
    assert list(run_by_marker) == GATE_RUN_MARKERS, "fast-gates run steps changed shape"

    workspace = tmp_path / "workspace"
    (workspace / "finhive").mkdir(parents=True)
    (workspace / "tests").mkdir()
    (workspace / "finhive" / "__init__.py").write_text("")
    (workspace / "tests" / "__init__.py").write_text("")
    # An unused import trips ruff's F401 by default -- a deliberate lint failure.
    (workspace / "finhive" / "_deliberately_broken.py").write_text("import os\n")

    markers = tmp_path / "markers"
    markers.mkdir()
    commands = [run_by_marker[marker] for marker in GATE_RUN_MARKERS]
    script = " && ".join(f"{cmd} && touch {markers}/{i}.done" for i, cmd in enumerate(commands))

    started = time.monotonic()
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=30,
    )
    elapsed = time.monotonic() - started

    assert result.returncode != 0, "expected the deliberately broken ruff target to fail the job"
    assert list(markers.iterdir()) == [], "a later gate ran after the lint failure"
    assert elapsed < 30, f"fast-gate short-circuit took {elapsed:.1f}s, over the 30s budget"


def _job(name: str) -> dict:
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert name in jobs, f"ci.yml has no `{name}` job (jobs: {sorted(jobs)})"
    return jobs[name]


def test_postgres_integration_lane_runs_and_cannot_pass_by_skipping() -> None:
    """Pins the job KCH-230 added (review finding: deleting it left every gate
    green).

    Migrations 0001-0005 shipped unrunnable behind tests that would have caught
    them, because no CI job executed tests/integration. This job is what closes
    that, and FINHIVE_REQUIRE_INTEGRATION is what stops it reporting green
    after skipping everything -- a lane that skips and a lane that passes look
    identical without it.
    """
    job = _job("postgres-integration")
    assert job.get("if") is None, "the integration lane must run unconditionally"
    assert not job.get("continue-on-error", False), "it must not tolerate failure"
    assert "postgres" in (job.get("services") or {}), "it needs a Postgres service"

    runs = [
        s for s in job["steps"]
        if "pytest tests/integration" in s.get("run", "")
        and s.get("if") is None
        and not s.get("continue-on-error", False)
    ]
    assert runs, "no unconditional step runs `pytest tests/integration`"
    env = runs[0].get("env") or {}
    assert env.get("TEST_DATABASE_URL"), "the lane skips without TEST_DATABASE_URL"
    assert str(env.get("FINHIVE_REQUIRE_INTEGRATION", "")) not in ("", "0"), (
        "without FINHIVE_REQUIRE_INTEGRATION a misconfigured lane skips and "
        "reports green -- see tests/integration/conftest.py"
    )


def test_the_mvp1_matrix_has_room_for_the_whole_suite() -> None:
    # CI run 49741479175 (PR #159, 2026-12-16): with 8,444 tests the 3.12 suite took 18m10s and
    # the job 19m30s; 3.11 and 3.13 hit the 20-minute limit and were cancelled with no failure.
    # Keep about 15 minutes of headroom over the slowest Python.
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert workflow["jobs"]["mvp1-regression-matrix"]["timeout-minutes"] >= 35


def _windows_parts() -> list[str]:
    nightly = yaml.safe_load(WORKFLOW.with_name("desktop-nightly.yml").read_text())
    return [p["tests"] for p in nightly["jobs"]["windows"]["strategy"]["matrix"]["include"]]


def _mvp1_parts() -> list[str]:
    matrix = _job("mvp1-regression-matrix")["strategy"]["matrix"]
    return [p["tests"] for p in matrix["part"]]


def test_the_parts_of_the_suite_leave_no_test_file_out() -> None:
    app = ROOT / "src" / "FinHive"
    files = {p.relative_to(app).as_posix() for p in (app / "tests").rglob("test_*.py")}
    assert len(files) > 300
    for parts in (_mvp1_parts(), _windows_parts()):
        run: set[str] = set()
        for part in parts:
            folder, *skips = part.split()
            kept = {f for f in files if f.startswith(folder.rstrip("/") + "/")}
            for skip in skips:
                kind, _, what = skip.partition("=")
                assert kind in ("--ignore", "--ignore-glob"), skip
                pattern = what if kind == "--ignore-glob" else f"{what}/*"
                kept = {f for f in kept if not fnmatch(f, pattern)}
            run |= kept
        assert files - run == set()


def test_the_finhive_app_api_suite_runs_on_postgres_16_and_cannot_fall_back_to_sqlite() -> None:
    """Lane PG: `tests/api` of the FinHive app on a Postgres 16 service, Python 3.12.

    Without FINHIVE_TEST_POSTGRES_URL the harness runs every test on SQLite and the job would
    report green having proved nothing about Postgres; with it, a wrong URL fails at the first
    connection, never skips."""
    job = _job("finhive-postgres")
    assert job.get("if") is None, "the Postgres suite must run unconditionally"
    assert not job.get("continue-on-error", False), "it must not tolerate failure"
    service = (job.get("services") or {}).get("postgres") or {}
    assert str(service.get("image", "")).startswith("postgres:16"), "Postgres 16, as Supabase"
    assert job.get("timeout-minutes", 0) <= 35, "within the 35-minute limit"

    setups = [s for s in job["steps"] if "setup-python" in s.get("uses", "")]
    assert setups and str(setups[0]["with"]["python-version"]) == "3.12"

    runs = [
        s for s in job["steps"]
        if "pytest ${{ matrix.part.tests }}" in s.get("run", "")
        and s.get("if") is None
        and not s.get("continue-on-error", False)
    ]
    assert runs, "no unconditional step runs the parts"
    parts = [p["tests"].split() for p in job["strategy"]["matrix"]["part"]]
    skipped = [{a.split("=")[1] for a in p if a.startswith("--ignore")} for p in parts]
    assert all(p[0] == "tests/api" for p in parts)
    assert skipped == [{"tests/api/test_api_[e-z]*"}, {"tests/api/test_api_[a-d]*"}]
    assert "tests/integration/test_migrations_on_postgres.py" in parts[1]
    assert "tests/integration/test_ledger_on_postgres.py" in parts[1]
    url = str((runs[0].get("env") or {}).get("FINHIVE_TEST_POSTGRES_URL", ""))
    assert url.startswith("postgresql://"), "without the URL every test runs on SQLite"
