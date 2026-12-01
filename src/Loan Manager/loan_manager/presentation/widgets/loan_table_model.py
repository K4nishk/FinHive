from collections.abc import Callable
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import QAbstractTableModel, Qt, QModelIndex
from PySide6.QtGui import QColor, QFont, QBrush
from loan_manager.application.dtos.loan_dto import LoanDTO
from loan_manager.domain.value_objects.status import LoanStatus

COLUMNS = [
    "SNo", "Ref ID", "B Name", "B Grp", "Amt",
    "D Name", "D Grp", "G Date", "D Date", "Status",
]
COL_IDX = {name: i for i, name in enumerate(COLUMNS)}

# The status delegate commits through this role (see status_combobox.py).
STATUS_EDIT_ROLE = Qt.ItemDataRole.UserRole + 1

# Text columns that save straight to a LoanUpdateDTO field. The depositor
# group is optional on a loan, but LoanUpdateDTO reads a blank as "leave
# alone", so it cannot be cleared from here and a blank is refused.
_TEXT_FIELDS = {
    COL_IDX["B Name"]: ("borrower_name", "Borrower name"),
    COL_IDX["B Grp"]: ("borrower_group", "Borrower group"),
    COL_IDX["D Name"]: ("depositor_name", "Depositor name"),
    COL_IDX["D Grp"]: ("depositor_group", "Depositor group"),
}


def parse_cell_edit(loan: LoanDTO, col: int, text: str):
    """Validate a typed edit. Return (field, value), or None if nothing changed.

    Raises ValueError with a message safe to show (it never echoes the input).
    Names and groups are lowercased here, as they are at write time. The amount
    is whole rupees: paise, negatives and text are refused, never truncated.
    """
    text = (text or "").strip()
    if col in _TEXT_FIELDS:
        field, label = _TEXT_FIELDS[col]
        if not text:
            raise ValueError(f"{label} cannot be blank.")
        value = text.lower()
        return None if value == (getattr(loan, field) or "") else (field, value)
    if col == COL_IDX["Amt"]:
        try:
            number = Decimal(text.replace(",", ""))
        except InvalidOperation:
            raise ValueError("Amount must be a whole number of rupees.") from None
        if not number.is_finite():
            raise ValueError("Amount must be a whole number of rupees.")
        if number < 0:
            raise ValueError("Amount cannot be negative.")
        if number != number.to_integral_value():
            raise ValueError("Amount must be whole rupees, with no paise.")
        value = int(number)
        return None if value == loan.amount else ("amount", value)
    if col == COL_IDX["Status"]:
        try:
            value = LoanStatus(text)
        except ValueError:
            raise ValueError("Status must be Active, Overdue, Pending or Paidoff.") from None
        return None if value == loan.status else ("status", value)
    raise ValueError("This column cannot be edited here.")


class LoanTableModel(QAbstractTableModel):
    def __init__(self, theme_manager, parent=None):
        super().__init__(parent)
        self._loans: list[LoanDTO] = []
        self._theme = theme_manager
        self._edit_handler: Callable[[LoanDTO, int, str], bool] | None = None

    def set_edit_handler(self, handler: Callable[[LoanDTO, int, str], bool] | None) -> None:
        """The model never saves. The owner of the model validates and saves.

        The handler gets (loan, column, typed text) and returns True only if
        the edit was saved; on False the cell keeps its old value.
        """
        self._edit_handler = handler

    def load(self, loans: list[LoanDTO]) -> None:
        self.beginResetModel()
        self._loans = loans
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._loans)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        loan = self._loans[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            return self._display_value(loan, col, index.row())

        if role == Qt.ItemDataRole.EditRole:
            return self._edit_value(loan, col)

        if role == Qt.ItemDataRole.BackgroundRole and col == COL_IDX["Status"]:
            colour_info = self._theme.get_status_colour(loan.status.value)
            return QBrush(QColor(colour_info["background"]))

        if role == Qt.ItemDataRole.ForegroundRole and col == COL_IDX["Status"]:
            colour_info = self._theme.get_status_colour(loan.status.value)
            return QBrush(QColor(colour_info["text"]))

        if role == Qt.ItemDataRole.FontRole and col == COL_IDX["Status"]:
            colour_info = self._theme.get_status_colour(loan.status.value)
            font = QFont()
            font.setBold(colour_info.get("bold", False))
            return font

        if role == Qt.ItemDataRole.UserRole:
            return loan

        return None

    def _edit_value(self, loan: LoanDTO, col: int) -> str:
        # The raw value, so an optional blank does not open as "Unknown".
        if col in _TEXT_FIELDS:
            return getattr(loan, _TEXT_FIELDS[col][0]) or ""
        return self._display_value(loan, col, 0)

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or role not in (Qt.ItemDataRole.EditRole, STATUS_EDIT_ROLE):
            return False
        if self._edit_handler is None or index.column() in (0, 1):
            return False
        loan = self.loan_at(index.row())
        if loan is None:
            return False
        return bool(self._edit_handler(loan, index.column(), str(value)))

    def replace_loan(self, loan: LoanDTO) -> None:
        """Swap one row in place after a save (no model reset mid-edit)."""
        for row, existing in enumerate(self._loans):
            if existing.reference_id == loan.reference_id:
                self._loans[row] = loan
                self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))
                return

    def _display_value(self, loan: LoanDTO, col: int, row: int) -> str:
        mapping = {
            0: str(row + 1),
            1: loan.reference_id,
            2: loan.borrower_name or "Unknown",
            3: loan.borrower_group or "Unknown",
            4: str(loan.amount),
            5: loan.depositor_name or "Unknown",
            6: loan.depositor_group or "Unknown",
            7: str(loan.giving_date) if loan.giving_date else "Unknown",
            8: str(loan.due_date) if loan.due_date else "Unknown",
            9: loan.status.value,
        }
        return mapping.get(col, "")

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        if index.column() in (0, 1):
            return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        return (
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEditable
        )

    def loan_at(self, row: int) -> LoanDTO | None:
        if 0 <= row < len(self._loans):
            return self._loans[row]
        return None
