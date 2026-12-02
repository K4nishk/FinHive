"""Journey 8: export every active loan to CSV."""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from .conftest import DEMO_ACTIVE_COUNT, answer_dialogs, button, click, ok_message_box, open_tab

pytestmark = pytest.mark.e2e


def test_export_csv_writes_every_active_loan_into_the_throwaway_data_folder(
    qtbot, window, tmp_path
):
    settings = open_tab(qtbot, window, "Settings")
    seen = []
    answers = answer_dialogs(ok_message_box(qtbot, seen))
    click(qtbot, button(settings, "Export CSV"))
    answers.check()

    message = window.statusBar().currentMessage()
    assert message.startswith("Exported to ")
    out = Path(message.removeprefix("Exported to "))
    assert tmp_path.resolve() in out.resolve().parents, f"export left tmp_path: {out}"
    assert out.suffix == ".csv" and out.exists()
    assert str(out) in seen[0]["text"]

    with out.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    header, body = rows[0], rows[1:]
    assert len(body) == DEMO_ACTIVE_COUNT
    assert any("2026_01_001" in line for line in body)
    assert header, "export has no header row"
