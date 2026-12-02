from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QFont, QTextOption
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from loan_manager.application.dtos.import_dto import ImportPreviewDTO


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


class ImportPreviewDialog(QDialog):
    """What the import will do, before it does it: rows ready, rows skipped
    and why, existing loans overwritten. Offers no Import button when there
    is nothing to import."""

    def __init__(self, preview: ImportPreviewDTO, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import preview")
        self.setModal(True)
        self.setMinimumWidth(520)
        self._proceed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)

        file_label = QLabel(Path(preview.file_path).name)
        file_label.setToolTip(preview.file_path)
        layout.addWidget(file_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch()

        if preview.file_error:
            # A text box, not a label: the message can end in a comma-separated
            # header line with no spaces, which a QLabel cannot wrap and clips.
            # Selectable, so that line can be copied into the file.
            layout.addWidget(self._text_box(preview.file_error, min_height=120))
            close_btn = QPushButton("Close")
            close_btn.clicked.connect(self.reject)
            buttons.addWidget(close_btn)
            layout.addLayout(buttons)
            return

        ready = preview.total_new + preview.total_overwrite
        layout.addWidget(self._label(
            f"Ready to import: {_plural(ready, 'row')} "
            f"({preview.total_new} new, {_plural(preview.total_overwrite, 'overwrite')})",
            bold=True,
        ))
        if preview.total_invalid:
            layout.addWidget(self._label(
                f"Will be skipped: {_plural(preview.total_invalid, 'row')} "
                "with problems, listed below."
            ))
        if preview.total_overwrite:
            ids = ", ".join(preview.sample_overwrite_ids[:10])
            layout.addWidget(self._label(
                f"{_plural(preview.total_overwrite, 'record')} will be overwritten: [{ids}].",
                bold=True,
            ))

        details = self._details(preview)
        if details:
            layout.addWidget(self._text_box(details, min_height=160))

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        proceed_btn = QPushButton(
            f"Import {_plural(ready, 'row')}" if ready else "Nothing to import"
        )
        proceed_btn.setObjectName("importProceed")
        proceed_btn.setEnabled(ready > 0)
        proceed_btn.setDefault(ready > 0)
        proceed_btn.clicked.connect(self._on_proceed)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(proceed_btn)
        layout.addLayout(buttons)

    @staticmethod
    def _text_box(text: str, min_height: int) -> QPlainTextEdit:
        box = QPlainTextEdit(text)
        box.setReadOnly(True)
        box.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        box.setMinimumHeight(min_height)
        return box

    @staticmethod
    def _label(text: str, bold: bool = False) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        if bold:
            font = QFont(label.font())
            font.setBold(True)
            label.setFont(font)
        return label

    @staticmethod
    def _details(preview: ImportPreviewDTO) -> str:
        sections = []
        if preview.problems:
            sections.append("Problems\n" + "\n".join(preview.problems))
        if preview.notes:
            sections.append("Notes\n" + "\n".join(preview.notes))
        if preview.column_map:
            mapped = "\n".join(f"{header} → {name}" for header, name in preview.column_map.items())
            if preview.ignored_columns:
                mapped += "\nNot imported: " + ", ".join(preview.ignored_columns)
            sections.append("Columns\n" + mapped)
        return "\n\n".join(sections)

    def _on_proceed(self) -> None:
        self._proceed = True
        self.accept()

    def should_proceed(self) -> bool:
        return self._proceed
