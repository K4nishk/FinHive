"""The scheduled desktop nightly tests `release` (Q200, was `development` by Q17); other triggers
keep their ref."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "desktop-nightly.yml"
SCHEDULED_REF = "${{ github.event_name == 'schedule' && 'release' || '' }}"


def _checkouts() -> dict[str, dict]:
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    found = {}
    for name, job in jobs.items():
        steps = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
        assert len(steps) == 1, name
        found[name] = steps[0]
    return found


def test_scheduled_run_checks_out_release_and_other_triggers_keep_their_ref() -> None:
    for name, step in _checkouts().items():
        # An empty `ref` makes actions/checkout use the event's own ref (manual, PR).
        assert step.get("with", {}).get("ref") == SCHEDULED_REF, name


def test_the_comment_no_longer_says_scheduled_runs_come_from_main() -> None:
    text = WORKFLOW.read_text()
    assert "schedule and workflow_dispatch only from the default branch" not in text
    assert "`release`" in text.split("pull_request:")[0]
