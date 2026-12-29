"""Reads a security spreadsheet (CSV or XLSX) into checked, normalised rows.

`read()` is the import path: it never guesses. A value it cannot read becomes
an error on that row, naming the field and the value, instead of `None` that a
caller later replaces with a default (an unreadable giving_date used to become
today). File-level problems -- no header line, a missing required column,
dates that mix day-first and month-first -- come back as `file_error`, once,
instead of as the same error on every row.

`parse()` keeps the old list-of-dicts contract for the legacy CSV-to-SQLite
migration.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from finhive_app.application.interfaces.spreadsheet import (
    ImportMessage,
    ParsedFile,
    ParsedRow,
    ReadLimits,
    SpreadsheetSource,
)
from finhive_app.application.interfaces.spreadsheet import (
    ImportMessageCode as Code,
)

FIELDS = (
    "borrower_name", "borrower_group", "amount", "giving_date",
    "depositor_name", "depositor_group", "due_date", "reference_id",
)
REQUIRED_COLUMNS = ("borrower_name", "amount")
DATE_FIELDS = ("giving_date", "due_date")
TEMPLATE_HEADER = ",".join(FIELDS)

# Header text, lowercased with every run of other characters turned into "_",
# mapped to the field it names. "Amount (INR)" -> "amount_inr" -> amount.
_ALIASES = {
    "borrower_name": "borrower_name", "borrower": "borrower_name", "name": "borrower_name",
    "borrower_group": "borrower_group", "group": "borrower_group",
    "amount": "amount", "amount_inr": "amount", "amount_rs": "amount",
    "security_amount": "amount", "principal": "amount",
    "giving_date": "giving_date", "given_date": "giving_date", "date_given": "giving_date",
    "start_date": "giving_date", "security_date": "giving_date",
    "depositor_name": "depositor_name", "depositor": "depositor_name",
    "lender": "depositor_name", "lender_name": "depositor_name",
    "depositor_group": "depositor_group", "lender_group": "depositor_group",
    "due_date": "due_date", "maturity_date": "due_date", "end_date": "due_date",
    "reference_id": "reference_id", "reference": "reference_id", "ref_id": "reference_id",
    "ref": "reference_id", "ref_no": "reference_id", "reference_no": "reference_id",
    "security_id": "reference_id",
}

_MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
_ISO_DATE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T].*)?$")
_NUMERIC_DATE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$")
_DAY_MONTH_NAME = re.compile(r"^(\d{1,2})[\s-]+([A-Za-z]+)\.?[\s,-]+(\d{4})$")
_MONTH_NAME_DAY = re.compile(r"^([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$")
_CURRENCY_PREFIX = re.compile(r"^(?:₹|rs\.?|inr)\s*")
# No `\s*` in front: a cell of 130,000 spaces then took a minute to search (the caller strips).
_CURRENCY_SUFFIX = re.compile(r"(?:₹|rs\.?|inr)$")
_PLAIN_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_MAX_AMOUNT_LENGTH = 100  # far above any amount; reading a number of a million digits takes hours


class _OverLimit(Exception):
    """A file went past a `ReadLimits` bound while it was being read."""

    def __init__(self, code: Code, message: str) -> None:
        super().__init__(code.value)
        self.code = code
        self.message = message


class CsvImportService:
    def __init__(self, limits: ReadLimits | None = None) -> None:
        self._limits = limits

    def bounded(self, limits: ReadLimits) -> CsvImportService:
        """The same reader, held to `limits` while it reads (the HTTP API's upload). The desktop
        keeps the unbounded one."""
        return CsvImportService(limits)

    def read(self, source: SpreadsheetSource) -> ParsedFile:
        """The SpreadsheetReader port: parse the bytes of one CSV or XLSX file."""
        if Path(source.file_name).suffix.lower() == ".xlsx":
            try:
                table = self._xlsx_table(source.data, self._limits)
            except _OverLimit as over:
                return _file_error(over.code, over.message)
        else:
            text = _decode(source.data)
            if text is None:
                return _file_error(Code.FILE_ENCODING, (
                    "The file is not UTF-8 or Windows text. In Excel, use "
                    "File > Save As > \"CSV UTF-8 (Comma delimited)\" and import that."
                ))
            table = _csv_table(text)

        table = [(line, cells) for line, cells in table if any(_text(c) for c in cells)]
        if not table:
            return _file_error(Code.FILE_EMPTY, "The file is empty.")

        header = table[0][1]
        positions, column_map, ignored, error = _map_header(header)
        if error:
            return _file_error(*error)

        date_cells = [
            (line, _text(cells[positions[f]]))
            for line, cells in table[1:]
            for f in DATE_FIELDS
            if f in positions and positions[f] < len(cells)
        ]
        day_first, warning_items, error = _date_order(date_cells)
        if error:
            return _file_error(*error)

        rows = [
            _parse_row(line, cells, len(header), positions, day_first)
            for line, cells in table[1:]
        ]
        return ParsedFile(
            rows=rows, column_map=column_map, ignored_columns=ignored,
            warnings=[w.message for w in warning_items], warning_items=warning_items,
        )

    def parse(self, file_path: str) -> list[dict]:
        """Legacy contract (csv_to_sqlite): one dict per row; an unreadable
        value is None. Raises ValueError on a file-level problem."""
        path = Path(file_path)
        parsed = self.read(SpreadsheetSource(path.name, path.read_bytes()))
        if parsed.file_error:
            raise ValueError(parsed.file_error)
        return [dict(row.values) for row in parsed.rows]

    @staticmethod
    def _xlsx_table(data: bytes, limits: ReadLimits | None = None) -> list[tuple[int, list]]:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise ImportError("openpyxl is required for XLSX import") from exc

        # data_only: a formula cell yields its last computed value, not "=B2*12".
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            if limits is None:
                return [
                    (line, list(row))
                    for line, row in enumerate(wb.active.iter_rows(values_only=True), start=1)
                ]
            return _bounded_xlsx_table(wb.active, limits)
        finally:
            wb.close()


def _bounded_xlsx_table(sheet, limits: ReadLimits) -> list[tuple[int, list]]:
    """The sheet's rows, read one at a time and never wider than `limits.max_columns`.

    openpyxl pads every row out to the sheet's last used column, so one cell in column XFD makes
    each row 16,384 values wide (S1: 12 KB of file cost 253 MiB). `max_col` stops that at the
    source, and a value in the column just past the limit refuses the file as too wide. The read
    stops at the first line past the row limit, so memory holds at most that many short rows.
    `limits.max_characters` bounds the text of all cells together."""
    table: list[tuple[int, list]] = []
    non_blank = characters = 0
    scanned_cap = 2 * limits.max_rows + 2  # blank rows cost time, not memory: cap them as well
    rows = sheet.iter_rows(values_only=True, max_col=limits.max_columns + 1)
    for line, row in enumerate(rows, start=1):
        if any(cell is not None for cell in row[limits.max_columns :]):
            raise _OverLimit(Code.FILE_TOO_MANY_COLUMNS, "The file has too many columns.")
        cells = list(row[: limits.max_columns])
        while cells and cells[-1] is None:  # the padding openpyxl adds out to max_col
            cells.pop()
        # An XLSX keeps a repeated text once, so a small file can name one long text in every cell.
        characters += sum(len(cell) for cell in cells if isinstance(cell, str))
        if characters > limits.max_characters:
            raise _OverLimit(Code.FILE_TOO_LARGE, "The file is too large once unpacked.")
        if cells:
            non_blank += 1
            table.append((line, cells))
        if non_blank > limits.max_rows + 1 or line > scanned_cap:
            raise _OverLimit(Code.FILE_TOO_MANY_ROWS, "The file has too many rows.")
    return table


# --- file shape ---------------------------------------------------------------


def _file_error(code: Code, message: str) -> ParsedFile:
    return ParsedFile(file_error=message, file_error_code=code)


def _decode(raw: bytes) -> str | None:
    # Excel's "CSV UTF-8" adds a BOM; its plain "CSV (Comma delimited)" on
    # Windows writes the ANSI code page (cp1252) instead.
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _csv_table(text: str) -> list[tuple[int, list]]:
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(",;\t", key=first.count)
    if not first.count(delimiter):
        delimiter = ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    table, previous_end = [], 0
    for cells in reader:
        table.append((previous_end + 1, cells))
        previous_end = reader.line_num
    return table


def _map_header(
    header: list,
) -> tuple[dict[str, int], dict[str, str], list[str], tuple[Code, str] | None]:
    positions: dict[str, int] = {}
    column_map: dict[str, str] = {}
    ignored: list[str] = []
    labels = [_text(cell) for cell in header]
    for index, label in enumerate(labels):
        if not label:
            continue
        name = _ALIASES.get(re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_"))
        if name is None:
            ignored.append(label)
            continue
        if name in positions:
            first = labels[positions[name]]
            return {}, {}, [], (Code.HEADER_DUPLICATE, (
                f"Two columns both look like {name}: '{first}' and '{label}'. "
                "Remove or rename one and import again."
            ))
        positions[name] = index
        column_map[label] = name

    if not positions:
        shown = ", ".join(label for label in labels if label)
        if any(_looks_like_a_value(cell) for cell in header):
            return {}, {}, [], (Code.HEADER_LOOKS_LIKE_DATA, (
                f"The first line looks like data, not column names: \"{shown}\".\n\n"
                "Add a line of column names at the top of the file, in the same order "
                "as your columns. The names the app understands are:\n"
                f"{TEMPLATE_HEADER}"
            ))
        return {}, {}, [], (Code.HEADER_UNRECOGNISED, (
            f"None of the column names were recognised ({shown}). "
            f"The names the app understands are:\n{TEMPLATE_HEADER}"
        ))

    missing = [name for name in REQUIRED_COLUMNS if name not in positions]
    if missing:
        found = ", ".join(label for label in labels if label)
        return {}, {}, [], (Code.HEADER_MISSING_REQUIRED, (
            f"Missing required column(s): {', '.join(missing)}. Columns found: {found}."
        ))
    return positions, column_map, ignored, None


def _looks_like_a_value(cell: object) -> bool:
    if isinstance(cell, (int, float, date)):
        return True
    text = _text(cell)
    return bool(text) and (_amount(text)[1] is None or _date(text, True)[1] is None)


def _date_order(
    cells: list[tuple[int, str]],
) -> tuple[bool, list[ImportMessage], tuple[Code, str] | None]:
    """Day-first (the app's default) unless the file proves month-first.

    A numeric date like 04/05/2026 reads either way, so one file must not be
    read both ways: a first part above 12 proves day-first, a second part
    above 12 proves month-first, and a file holding both is refused rather
    than half-misread.
    """
    day_proof = month_proof = ambiguous = None
    for line, text in cells:
        match = _NUMERIC_DATE.match(text)
        if not match:
            continue
        first, second = int(match.group(1)), int(match.group(2))
        if first > 12 >= second:
            day_proof = day_proof or (line, text)
        elif second > 12 >= first:
            month_proof = month_proof or (line, text)
        elif first != second:
            ambiguous = ambiguous or (line, text)

    if day_proof and month_proof:
        return True, [], (Code.DATES_MIXED_ORDER, (
            f"Dates mix day/month order: '{day_proof[1]}' (line {day_proof[0]}) is day first "
            f"but '{month_proof[1]}' (line {month_proof[0]}) is month first. "
            "Make them consistent and import again."
        ))
    if month_proof:
        return False, [ImportMessage(
            Code.DATES_READ_MONTH_FIRST,
            f"Dates were read as month/day/year (from '{month_proof[1]}').",
        )], None
    if ambiguous and not day_proof:
        return True, [ImportMessage(
            Code.DATES_AMBIGUOUS_DAY_FIRST,
            f"Dates like '{ambiguous[1]}' were read as day/month/year. "
            "If your file uses month/day/year, those dates will be wrong.",
        )], None
    return True, [], None


# --- one row ------------------------------------------------------------------


def _parse_row(
    line: int, cells: list, header_width: int, positions: dict[str, int], day_first: bool
) -> ParsedRow:
    def cell(name: str) -> object:
        index = positions.get(name)
        return cells[index] if index is not None and index < len(cells) else None

    errors: list[tuple[Code, str | None, str]] = []  # (code, field, text)
    notes: list[tuple[Code, str | None, str]] = []
    if any(_text(c) for c in cells[header_width:]):
        errors.append((
            Code.ROW_EXTRA_CELLS, None,
            f"has {len(cells)} values but the header has {header_width} columns; "
            "a value containing a comma (like 1,00,000) must be in quotes",
        ))

    values: dict = {name: _clean_name(cell(name)) for name in
                    ("borrower_name", "borrower_group", "depositor_name", "depositor_group")}

    amount, problem = _amount(cell("amount"))
    values["amount"] = amount
    if problem:
        errors.append((problem[0], "amount", problem[1]))

    for name in DATE_FIELDS:
        value, problem = _date(cell(name), day_first)
        values[name] = value
        if problem:
            errors.append((problem[0], name, f"{name} {problem[1]}"))
    if values["giving_date"] is None and not any(e[1] == "giving_date" for e in errors):
        notes.append((
            Code.GIVING_DATE_BLANK, "giving_date",
            "giving_date is blank; today's date will be used",
        ))

    values["reference_id"] = _text(cell("reference_id")) or None
    return ParsedRow(
        line=line, values=values,
        errors=tuple(e[2] for e in errors), notes=tuple(n[2] for n in notes),
        error_items=tuple(ImportMessage(c, f"Line {line}: {t}", line, f) for c, f, t in errors),
        note_items=tuple(ImportMessage(c, f"Line {line}: {t}", line, f) for c, f, t in notes),
    )


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


# A `'` the exporter put in front of a formula character (`'=x`, or `a;'=x`): not part of the name.
_EXPORT_QUOTE = re.compile(r"(^|[;\r\n])'(?=[=+\-@\t\r])")


def _clean_name(value: object) -> str | None:
    text = _EXPORT_QUOTE.sub(r"\1", _text(value))
    return text.lower() if text else None


def _amount(value: object) -> tuple[int | None, tuple[Code, str] | None]:
    """Whole rupees from '1,00,000', '₹ 2,500', 'Rs. 300', '50000.00'.
    Paise are an error, never truncated: amounts are whole rupees."""
    if isinstance(value, bool):
        return None, (Code.AMOUNT_NOT_NUMBER, f"amount '{value}' is not a number")
    if isinstance(value, int):
        return (value, None) if value >= 0 else (
            None, (Code.AMOUNT_NEGATIVE, f"amount '{value}' is negative")
        )
    text = _text(value)
    if not text:
        return None, (Code.REQUIRED_BLANK, "amount is blank")
    cleaned = _CURRENCY_SUFFIX.sub("", _CURRENCY_PREFIX.sub("", text.lower())).rstrip()
    cleaned = cleaned.replace(",", "").replace(" ", "")
    if cleaned.startswith("-"):
        return None, (Code.AMOUNT_NEGATIVE, f"amount '{text}' is negative")
    if not _PLAIN_NUMBER.fullmatch(cleaned):
        return None, (Code.AMOUNT_NOT_NUMBER, f"amount '{text}' is not a number")
    if len(cleaned) > _MAX_AMOUNT_LENGTH:
        return None, (Code.VALUE_OUT_OF_RANGE, "amount is too large")
    number = Decimal(cleaned)
    if number != number.to_integral_value():
        return None, (Code.AMOUNT_HAS_PAISE, f"amount '{text}' has paise; amounts are whole rupees")
    return int(number), None


def _date(value: object, day_first: bool) -> tuple[date | None, tuple[Code, str] | None]:
    """(date, None), (None, None) when blank, or (None, problem)."""
    if isinstance(value, datetime):
        return value.date(), None
    if isinstance(value, date):
        return value, None
    text = _text(value)
    if not text:
        return None, None
    try:
        if match := _ISO_DATE.match(text):
            year, month, day = (int(g) for g in match.groups()[:3])
        elif match := _NUMERIC_DATE.match(text):
            first, second, year = (int(g) for g in match.groups())
            day, month = (first, second) if day_first else (second, first)
        elif match := _DAY_MONTH_NAME.match(text):
            day, month, year = int(match.group(1)), _month(match.group(2)), int(match.group(3))
        elif match := _MONTH_NAME_DAY.match(text):
            month, day, year = _month(match.group(1)), int(match.group(2)), int(match.group(3))
        else:
            raise ValueError
        return date(year, month, day), None
    except ValueError:
        return None, (
            Code.DATE_UNREADABLE,
            f"'{text}' is not a date (use YYYY-MM-DD or DD/MM/YYYY)",
        )


def _month(name: str) -> int:
    """'Jan', 'January', 'Sept' -> month number; anything else is not a month."""
    name = name.lower()
    for number, full in enumerate(_MONTHS, start=1):
        if len(name) >= 3 and (full.startswith(name) or (full == "september" and name == "sept")):
            return number
    raise ValueError(name)
