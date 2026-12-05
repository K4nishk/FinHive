"""The one writer behind every loan export: the desktop's `ExportLoans`, the API's
`GET /api/loans/export` and the report export all go through it.

CWE-1236 (formula injection): a spreadsheet program treats a cell that starts with `=`, `+`,
`-`, `@`, a tab or a carriage return as a formula, so a borrower named `=HYPERLINK(...)` would run
on the person who opens the export. `guard_cell` puts a `'` in front of such a text cell, in both
formats, so the cell shows its text and nothing runs. Every text cell goes through it here and
nowhere else, so no writer can forget it.
"""
from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

# The six characters OWASP lists: = + - @ TAB CR.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def guard_cell(value: str) -> str:
    """The text a spreadsheet may safely show: `value`, with a leading `'` when it starts with a
    formula character (CWE-1236). Any other text is returned as it is."""
    if value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def _cell(value: Any) -> str:
    """One cell's text: an enum shows its value (`Active`, not `LoanStatus.ACTIVE`), None is
    blank, and the text goes through the guard."""
    if value is None:
        return ""
    return guard_cell(str(getattr(value, "value", value)))


class CsvExportService:
    LOAN_FIELDS = [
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

    def loans_csv(self, loans: list) -> bytes:
        """The loans as a UTF-8 CSV, in memory: nothing is written to disk."""
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=self.LOAN_FIELDS)
        writer.writeheader()
        for loan in loans:
            writer.writerow({f: _cell(getattr(loan, f, None)) for f in self.LOAN_FIELDS})
        return buffer.getvalue().encode("utf-8")

    def loans_xlsx(self, loans: list) -> bytes:
        """The loans as an XLSX workbook, in memory (openpyxl)."""
        try:
            from openpyxl import Workbook
        except ImportError:
            raise ImportError("openpyxl is required for XLSX export")

        wb = Workbook()
        ws = wb.active
        ws.title = "Loans"
        ws.append(self.LOAN_FIELDS)
        for loan in loans:
            ws.append([_cell(getattr(loan, f, None)) for f in self.LOAN_FIELDS])
        buffer = io.BytesIO()
        wb.save(buffer)
        return buffer.getvalue()

    def write_loans(self, loans: list, path: str) -> None:
        """Write LoanDTO list to CSV."""
        self._save(path, self.loans_csv(loans))

    def write_loans_xlsx(self, loans: list, path: str) -> None:
        """Write LoanDTO list to XLSX using openpyxl."""
        self._save(path, self.loans_xlsx(loans))

    @staticmethod
    def _save(path: str, data: bytes) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)

    def write_report(self, report: Any, path: str) -> None:
        """Write ReportDTO to CSV."""
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=self.REPORT_FIELDS)
        writer.writeheader()
        for rec in report.records:
            row = {}
            for field in self.REPORT_FIELDS:
                row[field] = _cell(getattr(rec, field, None))
            writer.writerow(row)
        self._save(path, buffer.getvalue().encode("utf-8"))
