from __future__ import annotations

from datetime import datetime
from typing import Callable

from loan_manager.application.interfaces.spreadsheet import ExportFile
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.infrastructure.csv.export_service import CsvExportService

CSV_TYPE = "text/csv"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class ExportSecurities:
    def __init__(self, uow_factory: Callable, list_name: str = "securities") -> None:
        """`list_name` names the file (and the sheet): `securities`, or `deposits`."""
        self._list_name = list_name
        self._get_securities = GetAllSecurities(uow_factory)
        self._export_service = CsvExportService()

    def execute(self, format: str = "csv") -> ExportFile:
        """Export all active securities as a CSV or XLSX file held in memory.
        The caller decides where the bytes go."""
        securities = self._get_securities.execute()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        xlsx = format == "xlsx"
        name = f"{self._list_name}_export_{timestamp}.{'xlsx' if xlsx else 'csv'}"
        # Built in memory by the one writer that guards every cell (CWE-1236); the desktop and
        # the API both come through here, so neither can skip the guard.
        data = (
            self._export_service.securities_xlsx(securities, self._list_name.capitalize())
            if xlsx
            else self._export_service.securities_csv(securities)
        )
        return ExportFile(name, XLSX_TYPE if xlsx else CSV_TYPE, data)
