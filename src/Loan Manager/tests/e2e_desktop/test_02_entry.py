"""Journey 2: add a loan on the Entry tab."""
from __future__ import annotations

from datetime import date

import pytest
from dateutil.relativedelta import relativedelta
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit

from .conftest import (
    DEMO_ACTIVE_COUNT,
    button,
    cell_text,
    click,
    column_values,
    open_tab,
    row_of,
    table_rows,
    type_into,
)

pytestmark = pytest.mark.e2e


def _field(entry, placeholder: str) -> QLineEdit:
    found = [e for e in entry.findChildren(QLineEdit) if e.placeholderText() == placeholder]
    assert len(found) == 1, placeholder
    return found[0]


def test_saving_a_new_loan_shows_a_status_message_and_a_new_row(qtbot, window):
    entry = open_tab(qtbot, window, "Entry")
    type_into(qtbot, _field(entry, "Enter borrower name"), "zed traders")
    type_into(qtbot, _field(entry, "Enter borrower group"), "zed group")
    type_into(qtbot, _field(entry, "Enter depositor name"), "yara fund")
    type_into(qtbot, _field(entry, "Enter amount"), "12345")
    # Due period: arrow up three times from "Not set" -> 3 months.
    qtbot.keyClick(entry._due_period, Qt.Key.Key_Up)
    qtbot.keyClick(entry._due_period, Qt.Key.Key_Up)
    qtbot.keyClick(entry._due_period, Qt.Key.Key_Up)
    assert entry._due_period.value() == 3

    click(qtbot, button(entry, "Save"))

    message = window.statusBar().currentMessage()
    today = date.today()
    expected_ref = f"{today.year}_{today.month:02d}_001"
    assert message == f"Loan saved successfully. Reference ID: {expected_ref}."

    view = open_tab(qtbot, window, "View")
    assert table_rows(view._table) == DEMO_ACTIVE_COUNT + 1
    row = row_of(view._table, expected_ref)
    assert cell_text(view._table, row, "B Name") == "zed traders"
    assert cell_text(view._table, row, "Amt") == "12345"
    assert cell_text(view._table, row, "G Date") == str(today)
    assert cell_text(view._table, row, "D Date") == str(today + relativedelta(months=3))
    assert "zed traders" in column_values(view._table, "B Name")
    # The form is cleared after a save.
    assert _field(entry, "Enter borrower name").text() == ""
