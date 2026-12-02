"""Journey 6: mark a loan paid off and see the pending report."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from .conftest import (
    REF_B1,
    button,
    click,
    open_tab,
    pick_menu_entry,
    table_rows,
    type_into,
)

pytestmark = pytest.mark.e2e


def test_marking_paid_off_queues_a_report_in_pending_approval(qtbot, window):
    approval = open_tab(qtbot, window, "Pending Approval")
    assert table_rows(approval._report_table) == 0
    view = open_tab(qtbot, window, "View")

    def confirm_paid_off(dialog):
        type_into(qtbot, dialog._interest_rate, "12")
        click(qtbot, button(dialog, "Mark Paid Off"))

    pick_menu_entry(qtbot, view._table, REF_B1, "Mark Paidoff", confirm_paid_off)

    assert window.statusBar().currentMessage().startswith(f"Paidoff report generated for {REF_B1}.")

    open_tab(qtbot, window, "Pending Approval")
    assert table_rows(approval._report_table) == 1
    select_row_cell = approval._report_table.visualRect(approval._report_table.model().index(0, 0))
    qtbot.mouseClick(
        approval._report_table.viewport(), Qt.MouseButton.LeftButton, pos=select_row_cell.center()
    )
    assert approval._approve_btn.isEnabled()
    records = approval._record_table.model()
    assert records.rowCount() == 1
    texts = [str(records.index(0, c).data()) for c in range(records.columnCount())]
    assert REF_B1 in texts
