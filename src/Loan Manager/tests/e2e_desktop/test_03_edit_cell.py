"""Journey 3: edit a cell in the View tab."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QCalendarWidget, QTableView

from .conftest import (
    REF_B1,
    answer_dialogs,
    button,
    cell_centre,
    cell_text,
    click,
    open_tab,
    row_of,
    sort_by_ref_id,
)

pytestmark = pytest.mark.e2e


def test_double_clicking_a_date_cell_opens_the_picker_and_saves_the_new_date(qtbot, window):
    view = open_tab(qtbot, window, "View")
    table = view._table
    sort_by_ref_id(qtbot, table)
    row = row_of(table, REF_B1)
    assert cell_text(table, row, "D Date") == "2026-04-02"

    def pick_next_day(dialog):
        calendar = dialog.findChild(QCalendarWidget)
        grid = calendar.findChild(QTableView)
        grid.setFocus()
        qtbot.keyClick(grid, Qt.Key.Key_Right)  # 2026-04-02 -> 2026-04-03
        click(qtbot, button(dialog, "OK"))

    answers = answer_dialogs(pick_next_day)
    pos = cell_centre(table, row, "D Date")
    # Click, then double-click: a bare synthetic double-click has no press
    # on record, so the view does not report it.
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    answers.check()

    row = row_of(table, REF_B1)
    assert cell_text(table, row, "D Date") == "2026-04-03"
    assert window.statusBar().currentMessage() == f"Loan {REF_B1} updated."


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Text cells look editable (flags say ItemIsEditable) but LoanTableModel has no "
        "setData, so a typed edit is thrown away. Fixed by #82 (lane H), which removes "
        "this marker."
    ),
)
def test_typing_into_a_text_cell_saves_the_new_value(qtbot, window):
    view = open_tab(qtbot, window, "View")
    table = view._table
    sort_by_ref_id(qtbot, table)
    row = row_of(table, REF_B1)
    assert table.editTriggers() & QAbstractItemView.EditTrigger.DoubleClicked
    pos = cell_centre(table, row, "B Name")
    # Click, then double-click, as in the date journey above: a bare synthetic
    # double-click has no press on record, so the editor would never open.
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    editor = table.viewport().focusWidget()
    assert type(editor).__name__ == "QLineEdit", "the cell editor did not open"
    qtbot.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClicks(editor, "renamed")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    assert cell_text(table, row_of(table, REF_B1), "B Name") == "renamed"
