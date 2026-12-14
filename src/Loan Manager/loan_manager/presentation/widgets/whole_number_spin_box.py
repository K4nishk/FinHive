"""A whole-number box that refuses "12.5" instead of reading it as 125.

A plain QSpinBox ignores the "." key and keeps the digits, so typing 12.5 stored 125 with no word
said (lane RATE sweep, owner-approved fix). Here a decimal point or a comma makes the entry a
refusal: the box shows why, keeps the value it had before the mark, and the screen that reads it
calls `confirm_whole_number` first, so nothing is ever saved from a refused entry.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import QMessageBox, QSpinBox, QToolTip, QWidget

# "." and "," (also the grouping mark), and the Arabic decimal and thousands separators.
_NOT_WHOLE = (".", ",", "٫", "٬")


class WholeNumberSpinBox(QSpinBox):
    def __init__(self, label: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._label = label
        self.refusal: str | None = None
        # `textEdited` fires for what a person types or pastes, never for the box putting a value
        # back, so a new clean entry or a step clears a refusal.
        self.lineEdit().textEdited.connect(self._on_typed)

    def _on_typed(self, text: str) -> None:
        if not any(mark in text for mark in _NOT_WHOLE):
            self.refusal = None

    def validate(self, text, pos):
        if any(mark in text for mark in _NOT_WHOLE):
            # Intermediate keeps what was typed on screen; the value is not changed by it.
            self.refusal = (
                f'{self._label} must be a whole number: "{text.strip()}" is not allowed. '
                "Type whole days or months only."
            )
            QToolTip.showText(self.mapToGlobal(QPoint(0, self.height())), self.refusal, self)
            return QValidator.State.Intermediate, text, pos
        return super().validate(text, pos)

    def fixup(self, text):
        # Qt's own repair drops the mark and keeps the digits ("1,5" became 15). Put back the value
        # the box held before the mark instead; the refusal stays until a clean entry is typed.
        return str(self.value())

    def setValue(self, value: int) -> None:
        self.refusal = None
        super().setValue(value)

    def stepBy(self, steps: int) -> None:
        # The arrows, the keys and the wheel step through Qt's own `stepBy`, which never calls the
        # Python `setValue`. A step puts a valid number on screen, so it replaces the refusal
        # (review N1, owner-approved): no screen may warn about a value the box no longer shows.
        self.refusal = None
        super().stepBy(steps)


def confirm_whole_number(box: WholeNumberSpinBox, parent: QWidget) -> bool:
    """True when the box holds what was typed; False, after saying why, after a refused entry."""
    if box.refusal is None:
        return True
    QMessageBox.warning(parent, "Whole number needed", box.refusal)
    box.setFocus()
    return False
