"""Read a sheet of Party and PAN: the file rules of a securities import (encoding, size, limits),
with its own two columns.
Other columns are ignored."""

from __future__ import annotations

import re
from pathlib import Path

from finhive_app.application.interfaces.spreadsheet import ImportMessageCode as Code
from finhive_app.application.interfaces.spreadsheet import (
    ParsedFile,
    ParsedRow,
    ReadLimits,
    SpreadsheetSource,
)
from finhive_app.infrastructure.csv.import_service import (
    CsvImportService,
    _csv_table,
    _decode,
    _file_error,
    _OverLimit,
    _text,
)

_COLUMNS = {
    "party": ("party", "party_name", "name", "borrower", "borrower_name", "depositor",
              "depositor_name", "customer", "customer_name"),
    "pan": ("pan", "pan_no", "pan_number", "pan_card", "pan_card_no", "pan_card_number"),
}
_ALIASES = {alias: name for name, aliases in _COLUMNS.items() for alias in aliases}


class PanSheetReader:
    def __init__(self, limits: ReadLimits | None = None) -> None:
        self._limits = limits

    def bounded(self, limits: ReadLimits) -> PanSheetReader:
        return PanSheetReader(limits)

    def read(self, source: SpreadsheetSource) -> ParsedFile:
        if Path(source.file_name).suffix.lower() == ".xlsx":
            try:
                table = CsvImportService._xlsx_table(source.data, self._limits)
            except _OverLimit as over:
                return _file_error(over.code, over.message)
        else:
            text = _decode(source.data)
            if text is None:
                return _file_error(Code.FILE_ENCODING, "The file is not UTF-8 or Windows text.")
            table = _csv_table(text)
        table = [(line, cells) for line, cells in table if any(_text(c) for c in cells)]
        if not table:
            return _file_error(Code.FILE_EMPTY, "The file is empty.")

        positions: dict[str, int] = {}
        for index, cell in enumerate(table[0][1]):
            label = re.sub(r"[^a-z0-9]+", "_", _text(cell).lower()).strip("_")
            name = _ALIASES.get(label)
            if name is None:
                continue
            if name in positions:
                return _file_error(Code.HEADER_DUPLICATE, "Two columns hold the same thing.")
            positions[name] = index
        if set(positions) != set(_COLUMNS):
            return _file_error(
                Code.HEADER_MISSING_REQUIRED, "The first line must name a Party and a PAN column."
            )
        return ParsedFile(
            rows=[
                ParsedRow(
                    line=line,
                    values={
                        name: _text(cells[at]) if at < len(cells) else ""
                        for name, at in positions.items()
                    },
                )
                for line, cells in table[1:]
            ]
        )
