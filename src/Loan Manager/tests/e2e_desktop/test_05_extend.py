"""Journey 5: extend a loan from the View tab's context menu."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from .conftest import (
    REF_B1,
    button,
    cell_text,
    click,
    open_tab,
    pick_menu_entry,
    row_of,
)

pytestmark = pytest.mark.e2e


def test_extending_a_loan_by_two_months_moves_giving_and_due_dates(qtbot, window):
    view = open_tab(qtbot, window, "View")
    table = view._table
    row = row_of(table, REF_B1)
    assert (cell_text(table, row, "G Date"), cell_text(table, row, "D Date")) == (
        "2026-01-02", "2026-04-02",
    )
    preview = []

    def extend_by_two_months(dialog):
        qtbot.keyClick(dialog._period_spin, Qt.Key.Key_Up)  # 1 -> 2
        preview.append("\n".join(lbl.text() for lbl in dialog.findChildren(QLabel)))
        click(qtbot, button(dialog, "Extend"))

    pick_menu_entry(qtbot, table, REF_B1, "Extend", extend_by_two_months)

    assert "New Due Date: 2026-06-02" in preview[0]
    row = row_of(table, REF_B1)
    assert cell_text(table, row, "G Date") == "2026-04-02"  # the old due date
    assert cell_text(table, row, "D Date") == "2026-06-02"
    assert window.statusBar().currentMessage() == f"Loan {REF_B1} extended successfully."
