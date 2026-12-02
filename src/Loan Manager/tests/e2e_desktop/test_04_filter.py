"""Journey 4: filter a column on the View tab.

Checkpoints from the conventions skill: bg3 -> 2 records, dg3 -> 4 records,
and the match is exact, so bg1 must not pull in bg13.
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QListWidget, QPushButton

from .conftest import (
    DEMO_ACTIVE_COUNT,
    button_named,
    click,
    column_values,
    open_tab,
    table_rows,
)

pytestmark = pytest.mark.e2e


def _filter_by(qtbot, view, column_label: str, value: str) -> None:
    """Open the column's popup, tick `value`, press Apply."""
    click(qtbot, button_named(view, f"Filter by {column_label}"))
    popup = QApplication.activePopupWidget()
    assert popup is not None, "filter popup did not open"
    items = popup.findChild(QListWidget)
    qtbot.waitUntil(lambda: items.count() > 0, timeout=3000)  # rendered on the next tick
    match = [i for i in range(items.count()) if items.item(i).text() == value]
    assert match, f"{value!r} not offered: {[items.item(i).text() for i in range(items.count())]}"
    rect = items.visualItemRect(items.item(match[0]))
    qtbot.mouseClick(items.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    item = items.item(match[0])
    qtbot.waitUntil(lambda: item.checkState() == Qt.CheckState.Checked, timeout=3000)
    apply_btn = [b for b in popup.findChildren(QPushButton) if b.accessibleName() == "Apply filter"]
    assert len(apply_btn) == 1
    click(qtbot, apply_btn[0])


def test_filtering_borrower_group_bg3_leaves_two_records(qtbot, window):
    view = open_tab(qtbot, window, "View")
    _filter_by(qtbot, view, "B Grp", "bg3")
    assert table_rows(view._table) == 2
    assert sorted(column_values(view._table, "B Name")) == ["b3", "b4"]
    assert "B Grp: bg3" in view._filter_summary_label.text()


def test_filtering_depositor_group_dg3_leaves_four_records(qtbot, window):
    view = open_tab(qtbot, window, "View")
    _filter_by(qtbot, view, "D Grp", "dg3")
    assert table_rows(view._table) == 4
    assert sorted(column_values(view._table, "B Name")) == ["b6", "b7", "b8", "b9"]


def test_filter_match_is_exact_so_bg1_does_not_pull_in_bg13(qtbot, window):
    view = open_tab(qtbot, window, "View")
    _filter_by(qtbot, view, "B Grp", "bg1")
    assert table_rows(view._table) == 2
    assert set(column_values(view._table, "B Grp")) == {"bg1"}


def test_clear_all_brings_every_loan_back(qtbot, window):
    view = open_tab(qtbot, window, "View")
    _filter_by(qtbot, view, "B Grp", "bg3")
    assert table_rows(view._table) == 2
    click(qtbot, button_named(view, "Clear all filters"))
    assert table_rows(view._table) == DEMO_ACTIVE_COUNT
