"""QAbstractTableModel for the Health tab's per-use-case table (lane I)."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from loan_manager.application.health_metrics import UseCaseStats

USE_CASE_COLUMNS = [
    "Use case",
    "Calls",
    "p50 ms",
    "p95 ms",
    "p99 ms",
    "Peak/min",
    "Refused",
    "Failure rate",
]


def format_ms(value: float | None) -> str:
    return "-" if value is None else f"{value:,.0f}"


def format_pct(value) -> str:
    return "-" if value is None else f"{float(value) * 100:.1f}%"


_NO_PARENT = QModelIndex()


class UseCaseHealthModel(QAbstractTableModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[UseCaseStats] = []

    def load(self, rows) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = _NO_PARENT) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = _NO_PARENT) -> int:
        return 0 if parent.isValid() else len(USE_CASE_COLUMNS)

    def headerData(self, section: int, orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return USE_CASE_COLUMNS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() > 0:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        return (
            row.name,
            str(row.calls),
            format_ms(row.latency.p50),
            format_ms(row.latency.p95),
            format_ms(row.latency.p99),
            str(row.peak_per_minute),
            str(row.refusals),
            format_pct(row.failure_rate),
        )[index.column()]
