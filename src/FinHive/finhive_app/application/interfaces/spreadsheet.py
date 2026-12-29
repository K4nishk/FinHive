"""Wave 0 contract (built by lane D): use-case changes an HTTP adapter needs (API-S1, S2, S4, S5).

Target path: src/FinHive/finhive_app/application/interfaces/spreadsheet.py
Built by: lane D. Used by: the import and export endpoints (wave 3), the desktop.

API-S1: the import takes the file's bytes, not a path, through a reader port.
  ImportSecurities(uow_factory, reader: SpreadsheetReader, clock=None)
  ImportSecurities.preview(source: SpreadsheetSource) -> ImportPreviewDTO
  ImportSecurities.commit(source, overwrite_existing=True, approved_overwrites=None) -> ImportResultDTO
  approved_overwrites is the preview's overwrite_ids ({reference_id: database id}). The
  commit replaces exactly those securities and adds the other rows; if the ledger no longer
  matches (a "new" row's id now exists, or an approved id changed), nothing is written.
  The desktop builds a SpreadsheetSource from the picked file. CsvImportService
  becomes the infrastructure implementation of SpreadsheetReader. This removes
  the application-to-infrastructure import (DEBT at import_securities.py:15).

API-S2: the export returns bytes.
  ExportSecurities.execute(format: str = "csv") -> ExportFile
  The desktop writes ExportFile.data to the path the person picks.

API-S4: each import message carries a code (see ImportMessageCode). The DTOs
  keep their strings for the desktop, and gain parallel structured lists.

API-S5: two writers can never get the same reference id.
  ISecurityRepository.add (insert only) raises DuplicateReferenceIdError when the
  reference_id is taken. CreateSecurity and ImportSecurities catch it, mint the next free
  id and try again, at most MAX_MINT_ATTEMPTS times. CreateSecurity then raises
  ReferenceIdUnavailableError.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Protocol

# Defined in the domain so ISecurityRepository.add can name it; re-exported here.
from finhive_app.domain.repositories.security_repository import (  # noqa: F401
    DuplicateReferenceIdError,
)

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_MINT_ATTEMPTS = 3


@dataclass(frozen=True)
class SpreadsheetSource:
    file_name: str  # the suffix (.csv or .xlsx) picks the parser
    data: bytes


@dataclass(frozen=True)
class ReadLimits:
    """What a reader may read from one file (wave 3, W-I fix cycle, S1): the HTTP API bounds a
    file from the network while it is read, not after. A reader that has no `bounded` method is
    checked afterwards by the caller instead."""

    max_rows: int  # lines below the header
    max_columns: int
    max_characters: int  # the text of all cells of a workbook together


class SpreadsheetReader(Protocol):
    def read(self, source: SpreadsheetSource) -> ParsedFile: ...


@dataclass(frozen=True)
class ExportFile:
    file_name: str
    content_type: (
        str  # text/csv or application/vnd.openxmlformats-officedocument.spreadsheetml.sheet
    )
    data: bytes


class ImportMessageCode(str, Enum):
    # whole-file
    FILE_ENCODING = "file_encoding"
    FILE_EMPTY = "file_empty"
    HEADER_LOOKS_LIKE_DATA = "header_looks_like_data"
    HEADER_UNRECOGNISED = "header_unrecognised"
    HEADER_DUPLICATE = "header_duplicate"
    HEADER_MISSING_REQUIRED = "header_missing_required"
    DATES_MIXED_ORDER = "dates_mixed_order"
    # the HTTP API only (wave 3, W-I): a file the reader could not open, or one over a limit
    FILE_UNREADABLE = "file_unreadable"
    FILE_TOO_LARGE = "file_too_large"
    FILE_TOO_MANY_ROWS = "file_too_many_rows"
    FILE_TOO_MANY_COLUMNS = "file_too_many_columns"  # too wide, or a header line too long to read
    # the whole import was undone because one row could not be saved
    ROW_SAVE_FAILED = "row_save_failed"
    # the import could not start: another writer holds the ledger's write lock (nothing written)
    LEDGER_BUSY = "ledger_busy"
    # the whole import was undone because the ledger changed after the preview
    LEDGER_CHANGED = "ledger_changed"
    # per row
    ROW_EXTRA_CELLS = "row_extra_cells"
    REQUIRED_BLANK = "required_blank"
    AMOUNT_NOT_NUMBER = "amount_not_number"
    AMOUNT_NEGATIVE = "amount_negative"
    AMOUNT_HAS_PAISE = "amount_has_paise"
    DATE_UNREADABLE = "date_unreadable"
    REFERENCE_ID_REPEATED = "reference_id_repeated"
    # the HTTP API's import rules (Q51, Q50): a row is refused, with no cell text in the reason
    REFERENCE_ID_RETIRED = "reference_id_retired"  # the id belonged to a security that is gone
    SECURITY_NOT_ACTIVE = "security_not_active"  # the id names an archived (paid-off) security
    VALUE_OUT_OF_RANGE = "value_out_of_range"  # a value no security could hold (length, size, date)
    VALUE_HAS_CONTROL_CHARACTER = "value_has_control_character"  # a name with a C0 control char
    # the two lists (Q209): a row whose id belongs to the other list; a deposit that exists
    REFERENCE_ID_OTHER_LIST = "reference_id_other_list"
    # notes and warnings
    GIVING_DATE_BLANK = "giving_date_blank"
    LEGACY_REFERENCE_ID = "legacy_reference_id"
    DATES_READ_MONTH_FIRST = "dates_read_month_first"
    DATES_AMBIGUOUS_DAY_FIRST = "dates_ambiguous_day_first"
    # preview warnings: the row is still imported
    SAME_AS_EXISTING = "same_as_existing"  # a row with no id equals an entry already in the list
    SAME_AS_ROW = "same_as_row"  # ... or another row of the file
    REPLACEMENT_WAITING = "replacement_waiting"  # an earlier replacement still waits for approval


@dataclass(frozen=True)
class ImportMessage:
    code: ImportMessageCode
    message: str  # the same text the desktop shows today
    line: Optional[int] = None
    field: Optional[str] = None
    # A warning names what the row repeats: an entry of the ledger, or another line of the file.
    reference_id: Optional[str] = None
    other_line: Optional[int] = None


@dataclass
class ParsedRow:
    line: int  # line in the file (the header is line 1), so the user can find it
    values: dict
    errors: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    # Parallel to errors and notes: the same text, with its code and field.
    error_items: tuple[ImportMessage, ...] = ()
    note_items: tuple[ImportMessage, ...] = ()


@dataclass
class ParsedFile:
    rows: list[ParsedRow] = field(default_factory=list)
    column_map: dict[str, str] = field(default_factory=dict)  # file header -> field
    ignored_columns: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    file_error: Optional[str] = None
    # Parallel to warnings and file_error.
    warning_items: list[ImportMessage] = field(default_factory=list)
    file_error_code: Optional[ImportMessageCode] = None
