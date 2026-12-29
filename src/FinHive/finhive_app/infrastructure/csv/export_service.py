"""The one writer behind every security export: the desktop's `ExportSecurities`, the API's
`GET /api/securities/export` and the report export all go through it.

CWE-1236 (formula injection): a spreadsheet program treats a cell that starts with `=`, `+`,
`-`, `@`, a tab or a carriage return as a formula, so a borrower named `=HYPERLINK(...)` would run
on the person who opens the export. Every text cell goes through this module and nowhere else, so
no writer can forget it:

- CSV: `guard_cell` puts a `'` in front of such a cell, and in front of such a character that
  follows `;`, CR or LF inside a cell (a reader whose list separator is `;` starts a new cell
  there). Every field is quoted (`QUOTE_ALL`, as OWASP advises).
- XLSX: the cell is written as an explicit text cell (`data_type "s"`), so it is never a formula
  and shows its text with no visible `'` (Q60). The importer drops one leading `'` that guards a
  formula character, so an exported CSV imports back to the same text.
- Both: the characters a spreadsheet file cannot hold (the C0 controls except TAB, LF, CR) are
  removed (Q59): one in a name must not break every export (S4).
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

# The six characters OWASP lists: = + - @ TAB CR.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
# A formula character that a `;`-separated reader would start a cell with: after `;`, CR or LF.
_AFTER_SEPARATOR = re.compile(r"([;\r\n])(?=[=+\-@\t\r])")
# What openpyxl refuses in a cell (`openpyxl.cell.cell.ILLEGAL_CHARACTERS_RE`): C0 controls except
# TAB, LF and CR. A test pins this to openpyxl's own pattern.
ILLEGAL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def clean_text(value: str) -> str:
    """`value` without the characters a spreadsheet file cannot hold (Q59)."""
    return ILLEGAL_CHARACTERS.sub("", value)


def guard_cell(value: str) -> str:
    """The text a spreadsheet may safely show, for a CSV: `value`, with a `'` in front of a
    formula character at its start and of one after `;`, CR or LF (CWE-1236). Any other text is
    returned as it is."""
    value = _AFTER_SEPARATOR.sub(r"\1'", value)
    if value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def _text(value: Any) -> str:
    """One cell's text: an enum shows its value (`Active`, not `SecurityStatus.ACTIVE`), None is
    blank, and the characters a file cannot hold are removed."""
    if value is None:
        return ""
    return clean_text(str(getattr(value, "value", value)))


def _cell(value: Any) -> str:
    """One CSV cell's text, through the guard."""
    return guard_cell(_text(value))


class CsvExportService:
    SECURITY_FIELDS = [
        "reference_id", "borrower_name", "borrower_group",
        "depositor_name", "depositor_group", "amount",
        "giving_date", "due_date", "status", "is_active",
    ]

    REPORT_FIELDS = [
        "reference_id", "borrower_name", "depositor_name",
        "depositor_group", "amount", "giving_date", "due_date",
        "extension_period", "extension_period_unit",
        "interest_rate", "commission_rate", "tds_flag",
        "interest_amount", "commission_amount", "tds_amount", "chq_amount",
        "post_extension_giving_date", "post_extension_due_date", "paidoff_date",
    ]

    def securities_csv(self, securities: list) -> bytes:
        """The securities as a UTF-8 CSV, in memory: nothing is written to disk."""
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=self.SECURITY_FIELDS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for security in securities:
            writer.writerow({f: _cell(getattr(security, f, None)) for f in self.SECURITY_FIELDS})
        return buffer.getvalue().encode("utf-8")

    def securities_xlsx(self, securities: list, sheet: str = "Securities") -> bytes:
        """The securities as an XLSX workbook, in memory (openpyxl)."""
        try:
            from openpyxl import Workbook
        except ImportError:
            raise ImportError("openpyxl is required for XLSX export")

        wb = Workbook()
        ws = wb.active
        ws.title = sheet
        ws.append(self.SECURITY_FIELDS)
        for security in securities:
            ws.append([_text(getattr(security, f, None)) for f in self.SECURITY_FIELDS])
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None:
                    # openpyxl reads a string that starts with `=` as a formula. An explicit text
                    # cell is never one, and shows its text as it is (Q60).
                    cell.data_type = "s"
        buffer = io.BytesIO()
        wb.save(buffer)
        return buffer.getvalue()

    def write_securities(self, securities: list, path: str) -> None:
        """Write SecurityDTO list to CSV."""
        self._save(path, self.securities_csv(securities))

    def write_securities_xlsx(self, securities: list, path: str) -> None:
        """Write SecurityDTO list to XLSX using openpyxl."""
        self._save(path, self.securities_xlsx(securities))

    @staticmethod
    def _save(path: str, data: bytes) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)

    def write_report(self, report: Any, path: str) -> None:
        """Write ReportDTO to CSV."""
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=self.REPORT_FIELDS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for rec in report.records:
            row = {}
            for field in self.REPORT_FIELDS:
                row[field] = _cell(getattr(rec, field, None))
            writer.writerow(row)
        self._save(path, buffer.getvalue().encode("utf-8"))
