"""Lane H-FIX1, slice 0: one hosted-mode setting, read in one place, off by default."""

from __future__ import annotations

from pathlib import Path

import pytest
from loan_manager import config

SRC = Path(config.__file__).resolve().parent  # .../loan_manager
REPO = SRC.parents[2]


def test_hosted_mode_is_off_by_default():
    assert config.hosted_mode({}) is False


@pytest.mark.parametrize("value", ["", "0", "true", "yes", "on", "2", " 0 "])
def test_only_the_exact_value_one_turns_hosted_mode_on(value):
    assert config.hosted_mode({"FINHIVE_HOSTED": value}) is False


@pytest.mark.parametrize("value", ["1", " 1 "])
def test_one_turns_hosted_mode_on(value):
    assert config.hosted_mode({"FINHIVE_HOSTED": value}) is True


def test_the_real_environment_is_read_when_none_is_given(monkeypatch):
    monkeypatch.delenv("FINHIVE_HOSTED", raising=False)
    assert config.hosted_mode() is False
    monkeypatch.setenv("FINHIVE_HOSTED", "1")
    assert config.hosted_mode() is True


def test_the_test_suite_itself_runs_with_hosted_mode_off():
    import os

    assert "FINHIVE_HOSTED" not in os.environ


def test_only_config_names_the_setting_in_the_application():
    """One place reads it: no other module of the app spells the variable."""
    named = [
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if "FINHIVE_HOSTED" in p.read_text(encoding="utf-8")
    ]
    assert named == ["config.py"]


def test_no_desktop_or_web_start_path_sets_the_hosted_setting():
    """The desktop (`main.py`), FinHive Web (`web_service.py`, its launchers) never set it."""
    paths = [
        SRC / "main.py",
        SRC / "web_service.py",
        SRC / "embedded_api.py",
        SRC.parent / "run_mac.sh",
        SRC.parent / "run_windows.bat",
        REPO / "run_local_mac.sh",
        REPO / "run_local_windows.bat",
    ]
    assert all(p.is_file() for p in paths)
    assert [p.name for p in paths if "FINHIVE_HOSTED" in p.read_text(encoding="utf-8")] == []
