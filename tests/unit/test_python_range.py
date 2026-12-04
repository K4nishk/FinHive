"""One supported Python range, 3.11 to 3.13 (decisions Q24 and Q25), across the package
metadata, CI and the docs. The launchers' own checks are in
`src/Loan Manager/tests/unit/test_launcher_python_and_env.py`.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml
from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
REQUIRED_CHECKS = ("MVP1 regression", "Fast gates", "Postgres integration")


def _jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _python_versions(job: dict) -> list[str]:
    return [
        str(step["with"]["python-version"])
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/setup-python@")
    ]


def test_requires_python_is_311_to_313() -> None:
    spec = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["requires-python"]

    accepted = {v for v in ("3.10", "3.11", "3.12", "3.13", "3.14") if v in SpecifierSet(spec)}

    assert accepted == {"3.11", "3.12", "3.13"}


def test_ruff_and_mypy_target_the_lowest_supported_python() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]

    assert cfg["ruff"]["target-version"] == "py311"
    assert cfg["mypy"]["python_version"] == "3.11"


def test_mvp1_regression_runs_the_whole_suite_and_the_e2e_step_on_each_supported_python() -> None:
    job = _jobs()["mvp1-regression-matrix"]

    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12", "3.13"]
    assert job["strategy"]["fail-fast"] is False  # one red version must not hide another
    assert _python_versions(job) == ["${{ matrix.python-version }}"]
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    assert "pytest tests/ -v --cov=loan_manager" in runs
    assert "pytest tests/e2e_desktop -m e2e" in runs  # the e2e step is in the matrix too


def test_fast_gates_and_postgres_integration_run_on_313() -> None:
    jobs = _jobs()

    assert _python_versions(jobs["fast-gates"]) == ["3.13"]
    assert _python_versions(jobs["postgres-integration"]) == ["3.13"]


def test_the_required_check_names_are_unchanged() -> None:
    names = {job["name"] for job in _jobs().values()}

    assert set(REQUIRED_CHECKS) <= names
    # exactly one job answers to each required name: a matrix job must not
    assert [j["name"] for j in _jobs().values()].count("MVP1 regression") == 1


def test_the_gate_job_needs_the_matrix_and_fails_if_any_version_failed() -> None:
    gate = _jobs()["mvp1-regression"]

    assert gate["name"] == "MVP1 regression"
    assert gate["needs"] == "mvp1-regression-matrix"
    # without always() a failed matrix would leave the gate SKIPPED, which counts as a pass
    assert gate["if"] in ("${{ always() }}", "always()")
    (step,) = gate["steps"]
    assert step["env"]["MATRIX_RESULT"] == "${{ needs.mvp1-regression-matrix.result }}"
    assert 'test "${MATRIX_RESULT}" = "success"' in step["run"]


def test_the_matrix_job_names_never_collide_with_a_required_check() -> None:
    name = _jobs()["mvp1-regression-matrix"]["name"]

    assert name == "MVP1 regression (${{ matrix.python-version }})"
    assert name not in REQUIRED_CHECKS


def test_the_gate_step_really_fails_for_every_result_but_success() -> None:
    import subprocess

    (step,) = _jobs()["mvp1-regression"]["steps"]
    outcomes = {}
    for result in ("success", "failure", "cancelled", "skipped", ""):
        done = subprocess.run(  # noqa: S603
            ["bash", "-c", step["run"]],  # noqa: S607
            env={"MATRIX_RESULT": result, "PATH": "/usr/bin:/bin"},
            capture_output=True,
        )
        outcomes[result] = done.returncode == 0

    assert outcomes == {"success": True, "failure": False, "cancelled": False,
                        "skipped": False, "": False}


def test_no_doc_or_skill_still_says_3_10_or_higher() -> None:
    files = [
        ROOT / "src" / "Loan Manager" / "README.md",
        ROOT / "docs" / "AskFinHive_instructions.md",
        ROOT / "docs" / "LOCAL_SETUP_MACOS.md",
        ROOT / "docs" / "LOCAL_SETUP_WINDOWS.md",
        ROOT / ".claude" / "skills" / "loan-manager-conventions" / "SKILL.md",
        ROOT / ".claude" / "skills" / "e2e-testing" / "plans" / "persona-d-startup.md",
    ]
    stale = re.compile(r"3\.10 or (higher|newer)|3\.10\+|Python >= 3\.10|3\.10[–-]3\.13")

    offenders = [f"{f.name}:{n}" for f in files for n, line in enumerate(
        f.read_text().splitlines(), 1) if stale.search(line)]

    assert offenders == []
