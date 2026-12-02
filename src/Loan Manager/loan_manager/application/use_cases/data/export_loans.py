from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable

from loan_manager.application.interfaces.spreadsheet import ExportFile
from loan_manager.application.use_cases.loans.get_loans import GetAllLoans
from loan_manager.infrastructure.csv.export_service import CsvExportService

CSV_TYPE = "text/csv"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class ExportLoans:
    def __init__(self, uow_factory: Callable) -> None:
        self._get_loans = GetAllLoans(uow_factory)
        self._export_service = CsvExportService()

    def execute(self, format: str = "csv") -> ExportFile:
        """Export all active loans as a CSV or XLSX file held in memory.
        The caller decides where the bytes go."""
        loans = self._get_loans.execute()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        xlsx = format == "xlsx"
        name = f"loans_export_{timestamp}.{'xlsx' if xlsx else 'csv'}"
        # The writers take a path, so the file is built in a scratch folder
        # and read back; nothing is left on disk.
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / name
            if xlsx:
                self._export_service.write_loans_xlsx(loans, str(path))
            else:
                self._export_service.write_loans(loans, str(path))
            data = path.read_bytes()
        return ExportFile(name, XLSX_TYPE if xlsx else CSV_TYPE, data)
