"""docs/CLOUD_MIGRATION.md is run by hand, so what it names must exist (as for the key runbook)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from finhive_app.tools import move_ledger

DOC = Path(__file__).resolve().parents[5] / "docs" / "CLOUD_MIGRATION.md"
TEXT = DOC.read_text(encoding="utf-8")


def test_every_command_and_option_of_the_guide_exists() -> None:
    modules = set(re.findall(r"-m (finhive_app[\w.]+)", TEXT))
    assert "finhive_app.tools.move_ledger" in modules
    assert all(importlib.util.find_spec(name) for name in modules)
    known = move_ledger._parser().format_help()
    for line in TEXT.splitlines():
        if "tools.move_ledger --" in line:
            assert all(flag in known for flag in re.findall(r"--[a-z-]+", line))


def test_the_guide_says_what_was_not_run_and_holds_no_key() -> None:
    assert "Not run on a real Supabase project." in TEXT
    assert not re.search(r"[A-Za-z0-9+/]{43}=", TEXT)
