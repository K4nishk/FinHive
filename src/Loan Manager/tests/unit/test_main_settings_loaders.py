"""main.py's settings loaders (DEBT row 21, ruff S110).

`_load_saved_theme` and `_load_custom_colours` read `settings.json` before the window opens. A
file they cannot read still gives the defaults (the dark theme, no custom colours), as before,
so the window opens the same. What changes: one log line with the error type only, never the
file's text, where there was `except Exception: pass`. The autouse `_redirect_data_paths`
fixture points `config.SETTINGS_FILE` at `tmp_path`.
"""

from __future__ import annotations

import logging

import loan_manager.config as config
import pytest
from loan_manager import main

BROKEN = '{"theme": "light", "custom_colours": {"accent": "private-borrower-name'


@pytest.fixture
def broken_settings():
    config.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SETTINGS_FILE.write_text(BROKEN, encoding="utf-8")


def test_an_unreadable_settings_file_gives_the_dark_theme_and_logs_the_error_type_only(
    broken_settings, caplog
):
    with caplog.at_level(logging.WARNING, logger="loan_manager.main"):
        assert main._load_saved_theme() == "dark"

    assert caplog.messages == ["Settings not read, the default theme is used: JSONDecodeError"]
    assert "private-borrower-name" not in caplog.text


def test_an_unreadable_settings_file_gives_no_custom_colours_and_logs_the_error_type_only(
    broken_settings, caplog
):
    with caplog.at_level(logging.WARNING, logger="loan_manager.main"):
        assert main._load_custom_colours() == {}

    assert caplog.messages == ["Settings not read, no custom colours are used: JSONDecodeError"]
    assert "private-borrower-name" not in caplog.text


def test_a_readable_settings_file_is_used_as_before_with_no_log_line(caplog):
    config.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SETTINGS_FILE.write_text(
        '{"theme": "light", "custom_colours": {"accent": "#123456"}}', encoding="utf-8"
    )

    with caplog.at_level(logging.WARNING, logger="loan_manager.main"):
        assert main._load_saved_theme() == "light"
        assert main._load_custom_colours() == {"accent": "#123456"}

    assert caplog.messages == []
