"""The product is FinHive. Its old name, "Loan Manager", must not come back in a tracked file.

The old name stays only where a value still uses it: to find the data of an older version on a PC
that has not updated yet, and in fingerprints of old commits. To add a mention, write FinHive
instead. If the old name is truly needed, add the exact phrase to KEPT with the reason.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Also finds a name that a line break splits, in prose or in a `#` comment.
OLD_NAME = re.compile(r"loan(?:[ _-]?|\s*\n[\s#]*)manager", re.IGNORECASE)

# Whole files: this test, the secret scan's fingerprints, which hold old commits' own paths, and
# the release of 7 December 2026, which stays as it was sent.
EXEMPT = (
    ".gitleaksignore",
    "output/FinHive/mvp/FinHive-web-mvp-2026-12-07.zip",
    "tests/unit/test_product_name.py",
)

# Only these exact phrases. A client's PC can still have the old folder: these move its data.
KEPT = {
    "src/FinHive/finhive_app/infrastructure/moved_data.py": ('OLD_APP_FOLDER = "Loan Manager"',),
    "src/FinHive/run_mac.sh": ("../Loan Manager/.env",),
    "src/FinHive/run_windows.bat": ("..\\Loan Manager\\.env",),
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
        if path in EXEMPT:
            continue
        if OLD_NAME.search(path):
            offenders.append(f"{path} (the file's own name)")
        text = _text(path)
        for phrase in KEPT.get(path, ()):
            text = text.replace(phrase, "")
        offenders += [f"{path}: {m.group()!r}" for m in OLD_NAME.finditer(text)]

    assert not offenders, f"say FinHive, not the old product name: {offenders}"


def test_every_kept_phrase_is_still_needed() -> None:
    stale = [f"{path}: {phrase}" for path, phrases in KEPT.items() for phrase in phrases
             if not (ROOT / path).is_file() or phrase not in _text(path)]
    assert not stale, f"remove these from KEPT: {stale}"
