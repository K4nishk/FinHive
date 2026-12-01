"""The import result box words failures correctly (plural, rollback)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from loan_manager.application.dtos.import_dto import ImportPreviewDTO, ImportResultDTO
from loan_manager.presentation.tabs import settings_tab as settings_tab_module
from loan_manager.presentation.tabs.settings_tab import SettingsTab
from PySide6.QtWidgets import QMessageBox, QWidget


class _FakeImport:
    result: ImportResultDTO

    def __init__(self, _uow) -> None:
        pass

    def preview(self, path):
        return ImportPreviewDTO(
            total_new=1, total_overwrite=0, sample_overwrite_ids=[], file_path=path
        )

    def commit(self, path, overwrite_existing=True):
        return type(self).result


class _AcceptingDialog:
    class DialogCode:
        Accepted = 1

    def __init__(self, *_a) -> None:
        pass

    def exec(self):
        return 1

    def should_proceed(self):
        return True


@pytest.fixture
def run_import(qapp, monkeypatch):
    boxes: list[SimpleNamespace] = []
    monkeypatch.setattr(
        settings_tab_module.QFileDialog, "getOpenFileName", lambda *a, **k: ("/x/in.csv", "")
    )
    monkeypatch.setattr(settings_tab_module, "ImportLoans", _FakeImport)
    monkeypatch.setattr(settings_tab_module, "ImportPreviewDialog", _AcceptingDialog)

    def fake_exec(self):
        # Copy the text now: the box is deleted once _on_import returns.
        boxes.append(SimpleNamespace(
            text=self.text(), informativeText=self.informativeText(),
            detailedText=self.detailedText(),
        ))
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)

    def run(result: ImportResultDTO) -> SimpleNamespace:
        _FakeImport.result = result
        # A plain QWidget stands in for the tab: _on_import only needs these
        # attributes and a widget to parent the message box to.
        tab = QWidget()
        tab._main_window = None
        tab._container = SimpleNamespace(get_uow=None)
        SettingsTab._on_import(tab)
        assert len(boxes) == 1
        return boxes[0]

    return run


def test_one_failed_row_uses_the_singular(run_import):
    box = run_import(ImportResultDTO(inserted=1, updated=0, skipped=0, errors=["Line 3: x"]))
    assert "1 row was not imported" in box.informativeText
    assert "1 rows" not in box.informativeText


def test_rollback_says_nothing_was_imported(run_import):
    box = run_import(ImportResultDTO(
        inserted=0, updated=0, skipped=2, rolled_back=True,
        errors=["Nothing was imported: line 2 could not be saved (RuntimeError)."],
    ))
    assert "Nothing was imported." in box.text
    assert "not imported" not in box.informativeText
    assert "line 2 could not be saved" in box.detailedText
