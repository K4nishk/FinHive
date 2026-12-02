"""ImportPreviewDialog shows why rows fail and never offers to import nothing."""
from __future__ import annotations

from loan_manager.application.dtos.import_dto import ImportPreviewDTO
from loan_manager.presentation.dialogs.import_preview_dialog import ImportPreviewDialog
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton


def _text(dialog) -> str:
    parts = [w.text() for w in dialog.findChildren(QLabel)]
    parts += [w.toPlainText() for w in dialog.findChildren(QPlainTextEdit)]
    return "\n".join(parts)


def _proceed(dialog) -> QPushButton | None:
    return dialog.findChild(QPushButton, "importProceed")


def test_file_error_is_shown_and_there_is_nothing_to_proceed_with(qapp):
    preview = ImportPreviewDTO(
        total_new=0, total_overwrite=0, sample_overwrite_ids=[], file_path="/x/in.csv",
        file_error="The first line looks like data, not column names.",
    )
    dialog = ImportPreviewDialog(preview)
    assert "not column names" in _text(dialog)
    assert _proceed(dialog) is None


def test_problem_rows_are_listed_with_their_reasons(qapp):
    preview = ImportPreviewDTO(
        total_new=1, total_overwrite=0, sample_overwrite_ids=[], file_path="/x/in.csv",
        total_invalid=1, problems=["Line 3: amount '12.5' has paise; amounts are whole rupees"],
    )
    dialog = ImportPreviewDialog(preview)
    assert "Line 3: amount '12.5'" in _text(dialog)
    button = _proceed(dialog)
    assert button is not None and button.isEnabled()
    assert "1" in button.text()


def test_proceed_is_disabled_when_no_row_can_be_imported(qapp):
    preview = ImportPreviewDTO(
        total_new=0, total_overwrite=0, sample_overwrite_ids=[], file_path="/x/in.csv",
        total_invalid=2, problems=["Line 2: borrower_name is blank", "Line 3: amount is blank"],
    )
    dialog = ImportPreviewDialog(preview)
    button = _proceed(dialog)
    assert button is not None and not button.isEnabled()


def test_disabled_button_says_nothing_to_import(qapp):
    preview = ImportPreviewDTO(
        total_new=0, total_overwrite=0, sample_overwrite_ids=[], file_path="/x/in.csv",
        total_invalid=1, problems=["Line 2: borrower_name is blank"],
    )
    dialog = ImportPreviewDialog(preview)
    button = _proceed(dialog)
    assert button is not None and button.text() == "Nothing to import"
