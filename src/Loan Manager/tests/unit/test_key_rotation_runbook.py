"""The hosted section of docs/security/key-rotation.md (lane KEYROT item 4, H-Q31).

The owner runs every cloud command by hand, so each command block must say "check before running"
in the step that holds it, the command it names must exist, and no key may be written in the page.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

DOC = Path(__file__).resolve().parents[4] / "docs" / "security" / "key-rotation.md"
SECTION = "## A hosted ledger"


def _hosted_section() -> str:
    text = DOC.read_text(encoding="utf-8")
    start = text.index(SECTION)
    end = text.index("\n## ", start + 1)
    return text[start:end]


def _steps(section: str) -> list[str]:
    """The numbered steps of the section, each from its number to the next one."""
    parts = re.split(r"(?m)^(?=\d+\. \*\*)", section)
    return [p for p in parts if re.match(r"\d+\. \*\*", p)]


def test_every_command_block_is_marked_check_before_running() -> None:
    steps = _steps(_hosted_section())
    assert len(steps) == 7  # make the key, deploy both, backup, job, check, deploy, disable
    for step in steps:
        if "```bash" in step:
            words = " ".join(step.lower().split())  # a marker may wrap over two lines
            assert "check before running" in words, step.splitlines()[0]


def test_the_job_runs_the_command_that_exists() -> None:
    section = _hosted_section()
    assert "--args=-m,loan_manager.tools.rotate_server_key,--backup-confirmed" in section
    assert importlib.util.find_spec("loan_manager.tools.rotate_server_key") is not None


def test_the_runbook_names_the_keys_by_name_and_never_writes_one() -> None:
    section = _hosted_section()
    for name in ("FINHIVE_MASTER_KEY_V1", "FINHIVE_MASTER_KEY_V2", "FINHIVE_KEY_VERSION"):
        assert name in section
    assert not re.search(r"[A-Za-z0-9+/]{43}=", section)  # a base64 key of 32 bytes
    assert "--data-file=-" in section  # the key goes by a pipe into Secret Manager, never a file


def test_the_old_key_is_disabled_not_destroyed() -> None:
    section = _hosted_section()
    assert "versions disable" in section
    assert "versions destroy" not in section
