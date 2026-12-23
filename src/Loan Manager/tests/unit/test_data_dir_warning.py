"""Decision 5 of the 2026-12-01 review: FINHIVE_DATA_DIR is kept, and the app
warns in its log whenever it is set, because a wrong value opens an empty
ledger that looks like lost data."""
from __future__ import annotations

import logging

from loan_manager.housekeeping import warn_if_data_dir_overridden


def test_a_set_data_dir_override_is_warned_about_in_the_log(caplog):
    with caplog.at_level(logging.WARNING):
        assert warn_if_data_dir_overridden({"FINHIVE_DATA_DIR": "/somewhere/else"}) is True
    assert any("FINHIVE_DATA_DIR is set" in r.getMessage() for r in caplog.records)


def test_no_override_means_no_warning(caplog):
    with caplog.at_level(logging.WARNING):
        assert warn_if_data_dir_overridden({"FINHIVE_DATA_DIR": "  "}) is False
    assert not any("FINHIVE_DATA_DIR" in r.getMessage() for r in caplog.records)
