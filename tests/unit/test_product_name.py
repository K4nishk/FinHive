"""The product is FinHive. Its old name, "Loan Manager", must not come back in a tracked file.

The old name stays only where it is history, or where it is a value that something still uses.
To add a mention, write FinHive instead. If the old name is truly needed, add the exact phrase
to KEPT with the reason.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Also finds a name that a line break splits, in prose or in a `#` comment.
OLD_NAME = re.compile(r"loan(?:[ _-]?|\s*\n[\s#]*)manager", re.IGNORECASE)

# The design folder keeps its name (a recorded decision), so a path to it is allowed anywhere.
DESIGN_FOLDER = re.compile(r"""output(?:[/\\]|" / ")Loan Manager""")

# History: records of what was true on their date, and data that was generated then.
HISTORY = (
    "output/Loan Manager/",
    "input/",
    "ops/linear/",
    "ops/gen_m11_csv.py",
    "docs/release_summary/",
    "docs/mvp1.1_plan.md",
    "docs/MVP1_1_ASK_FINHIVE.md",
    "docs/architecture_checkpoint_sovereign_backend.md",
    ".claude/skills/e2e-testing/findings.md",
    ".gitleaksignore",  # fingerprints of old commits
    "tests/unit/test_product_name.py",
)

# Live files: only these exact phrases.
KEPT = {
    # A client's PC can still have the old folder. These move its data, or keep it private.
    "src/FinHive/finhive_app/infrastructure/moved_data.py": (
        "src/Loan Manager", 'OLD_APP_FOLDER = "Loan Manager"'),
    "src/FinHive/tests/unit/infrastructure/test_moved_data.py": ("src/Loan Manager/data",),
    "src/FinHive/run_mac.sh": (
        'was called "Loan Manager" before', "../Loan Manager/.env", "src/Loan Manager/data"),
    "src/FinHive/run_windows.bat": (
        'was called "Loan Manager" before', "..\\Loan Manager\\.env", "src\\Loan Manager\\data"),
    "docs/LOCAL_SETUP_MACOS.md": ("the `Loan Manager` folder", "src/Loan Manager"),
    "docs/LOCAL_SETUP_WINDOWS.md": ("the `Loan Manager` folder", "src\\Loan Manager"),
    "docs/testing/WINDOWS_TEST_PLAYBOOK.md": ("..\\Loan Manager",),
    ".gitignore": ("src/Loan Manager/",),
    ".dockerignore": ("src/Loan Manager",),
    "tests/unit/test_gitignore_npi.py": ("src/Loan Manager/",),
    # The Arize project: a new name would split the traces in two.
    "src/FinHive/finhive_app/infrastructure/tracing/arize.py": ("finhive-loan-manager",),
    # The job can be a required check in the branch protection.
    ".github/workflows/ci.yml": ("loan-manager-postgres:", "name: Loan Manager on Postgres"),
    "tests/unit/test_ci_workflow.py": ('_job("loan-manager-postgres")',),
    # Guides to the removed desktop window, marked out of date.
    "src/FinHive/user_guides/mac_guide.md": ("/path/to/LoanManager",),
    "src/FinHive/user_guides/windows_guide.md": ("\\path\\to\\LoanManager",),
}


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8", errors="ignore")


def test_no_tracked_file_uses_the_old_product_name() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, text=True)
    tracked = [p for p in listed.stdout.split("\0") if p and (ROOT / p).is_file()]
    assert len(tracked) > 100, "git listed too few files for this check to mean anything"

    offenders = []
    for path in tracked:
        if path.startswith(HISTORY):
            continue
        if OLD_NAME.search(path):
            offenders.append(f"{path} (the file's own name)")
        text = DESIGN_FOLDER.sub("", _text(path))
        for phrase in KEPT.get(path, ()):
            text = text.replace(phrase, "")
        offenders += [f"{path}: {m.group()!r}" for m in OLD_NAME.finditer(text)]

    assert not offenders, f"say FinHive, not the old product name: {offenders}"


def test_every_kept_phrase_is_still_needed() -> None:
    stale = [f"{path}: {phrase}" for path, phrases in KEPT.items() for phrase in phrases
             if not (ROOT / path).is_file() or phrase not in _text(path)]
    assert not stale, f"remove these from KEPT: {stale}"
