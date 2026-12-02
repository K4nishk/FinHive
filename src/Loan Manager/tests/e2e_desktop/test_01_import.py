"""Journey 1: import a spreadsheet from the Settings tab.

Pick a file (the native file dialog is patched), read the preview counts,
click Import, read the result box, and find the new loans on the View tab.
"""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QFileDialog, QLabel, QPlainTextEdit, QPushButton

from .conftest import (
    DEMO_ACTIVE_COUNT,
    answer_dialogs,
    button,
    click,
    column_values,
    ok_message_box,
    open_tab,
    table_rows,
)

pytestmark = pytest.mark.e2e

CSV_TEXT = (
    "borrower_name,borrower_group,amount,giving_date,due_date,depositor_name\n"
    "import one,import grp,11000,2026-05-01,2026-08-01,import dep\n"
    "import two,import grp,22000,2026-05-02,2026-08-02,import dep\n"
    ",import grp,33000,2026-05-03,2026-08-03,import dep\n"
)


def test_import_previews_counts_imports_and_lists_skipped_rows(
    qtbot, window, tmp_path, monkeypatch
):
    source = tmp_path / "to_import.csv"
    source.write_text(CSV_TEXT, encoding="utf-8")
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(source), ""))
    )
    view = open_tab(qtbot, window, "View")
    assert table_rows(view._table) == DEMO_ACTIVE_COUNT
    settings = open_tab(qtbot, window, "Settings")

    preview, result = {}, []

    def read_preview(dialog):
        preview["labels"] = [lbl.text() for lbl in dialog.findChildren(QLabel)]
        preview["details"] = "\n".join(
            box.toPlainText() for box in dialog.findChildren(QPlainTextEdit)
        )
        click(qtbot, dialog.findChild(QPushButton, "importProceed"))

    answers = answer_dialogs(read_preview, ok_message_box(qtbot, result))
    click(qtbot, button(settings, "Import Legacy Data"))
    answers.check()

    # Preview: two rows ready, one skipped, and the reason names the line.
    joined = "\n".join(preview["labels"])
    assert "Ready to import: 2 rows (2 new, 0 overwrites)" in joined
    assert "Will be skipped: 1 row" in joined
    assert "Line 4" in preview["details"] and "borrower_name" in preview["details"]

    # Result box: counts, and the skipped row with its reason in the details.
    assert "Inserted: 2" in result[0]["text"]
    assert "Skipped: 1" in result[0]["text"]
    assert "Line 4" in result[0]["details"]

    # The View tab shows the new loans, and not the skipped one.
    open_tab(qtbot, window, "View")
    assert table_rows(view._table) == DEMO_ACTIVE_COUNT + 2
    names = column_values(view._table, "B Name")
    assert "import one" in names and "import two" in names
