"""Journey 7: calculate, generate the report, approve it."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from .conftest import (
    answer_dialogs,
    button,
    click,
    open_tab,
    table_rows,
    type_into,
)

pytestmark = pytest.mark.e2e


def _click_first_row(qtbot, table) -> None:
    rect = table.visualRect(table.model().index(0, 0))
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())


def test_calculate_generate_report_and_approve_it(qtbot, window):
    calc = open_tab(qtbot, window, "Calculator")
    # Borrower group bg3 holds b3 (15000) and b4 (20000).
    type_into(qtbot, calc._borrower_group_filter.lineEdit(), "bg3")
    type_into(qtbot, calc._interest_rate, "12")
    type_into(qtbot, calc._commission_rate, "1")

    shown = {}

    def read_and_generate(dialog):
        shown["rows"] = dialog._table.rowCount()
        shown["refs"] = [dialog._table.item(r, 0).text() for r in range(dialog._table.rowCount())]
        shown["summary"] = next(
            lbl.text()
            for lbl in dialog.findChildren(QLabel)
            if lbl.text().startswith("Total Amount")
        )
        click(qtbot, button(dialog, "Generate Report"))

    answers = answer_dialogs(read_and_generate)
    click(qtbot, button(calc, "Calculate"))
    answers.check()

    assert shown["rows"] == 2
    assert shown["summary"].startswith("Total Amount: 35000")
    assert window.statusBar().currentMessage().startswith("Report ")
    assert "generated successfully" in window.statusBar().currentMessage()

    # The report is waiting in Pending Approval.
    approval = open_tab(qtbot, window, "Pending Approval")
    assert table_rows(approval._report_table) == 1
    _click_first_row(qtbot, approval._report_table)
    assert sorted(
        str(approval._record_table.model().index(r, 0).data())
        for r in range(approval._record_table.model().rowCount())
    ) == sorted(shown["refs"])
    assert approval._approve_btn.isEnabled()

    # Approve it. A plain approval asks nothing; any dialog here is a failure.
    click(qtbot, approval._approve_btn)

    assert window.statusBar().currentMessage().endswith("approved.")
    assert table_rows(approval._report_table) == 0
    assert table_rows(approval._approved_table) == 1
