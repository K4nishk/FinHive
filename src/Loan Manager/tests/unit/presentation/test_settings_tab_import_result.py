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
    commit_kwargs: dict

    def __init__(self, _uow) -> None:
        pass

    def preview(self, source):
        return ImportPreviewDTO(
            total_new=1, total_overwrite=1, sample_overwrite_ids=["2026_01_001"],
            overwrite_ids={"2026_01_001": 7}, file_path=source.file_name,
        )

    def commit(self, source, overwrite_existing=True, approved_overwrites=None):
        type(self).commit_kwargs = {
            "overwrite_existing": overwrite_existing, "approved_overwrites": approved_overwrites,
        }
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
def run_import(qapp, monkeypatch, tmp_path):
    boxes: list[SimpleNamespace] = []
    picked = tmp_path / "in.csv"
    picked.write_text("borrower_name,amount\nalice,100\n", encoding="utf-8")
    monkeypatch.setattr(
        settings_tab_module.QFileDialog, "getOpenFileName", lambda *a, **k: (str(picked), "")
    )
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
        # The tab asks the Container for its importer (seam API-S1).
        tab._container = SimpleNamespace(get_import_loans=lambda: _FakeImport(None))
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


def test_the_commit_gets_the_exact_loans_the_preview_showed_the_owner(run_import):
    run_import(ImportResultDTO(inserted=1, updated=1, skipped=0, errors=[]))
    assert _FakeImport.commit_kwargs == {
        "overwrite_existing": True, "approved_overwrites": {"2026_01_001": 7},
    }
