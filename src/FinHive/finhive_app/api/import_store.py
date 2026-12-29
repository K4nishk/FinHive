"""What the import routes keep between the upload and the commit (wave 3, lane W-I; R6.3 to R6.5).

A preview holds the uploaded file's bytes (client data) so that the commit can read the file
again: the commit decides on the book as it is then, not on what the preview saw. That data lives
in THIS object, in memory only. It is never written to disk, not even as a temporary file, and
it goes after `PREVIEW_TTL_SECONDS` (30 minutes), on commit, or on `DELETE`.

Limits keep an untrusted file from filling the memory of the process: a cap on live previews
(per person and in all), and `GuardedReader` bounds what a file may unpack to.
"""

from __future__ import annotations

import io
import logging
import re
import secrets
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass

from finhive_app.application.interfaces.identity import Principal
from finhive_app.application.interfaces.spreadsheet import (
    ImportMessageCode,
    ParsedFile,
    ReadLimits,
    SpreadsheetReader,
    SpreadsheetSource,
)

logger = logging.getLogger(__name__)

PREVIEW_TTL_SECONDS = 30 * 60
MAX_PREVIEWS_PER_USER = 5
MAX_PREVIEWS = 20
# What a file may unpack to and how many rows it may hold. A ledger is thousands of rows, not
# millions; a zip of a few MiB can unpack to gigabytes, so the unpacked size is checked first.
MAX_UNPACKED_BYTES = 40 * 1024 * 1024
MAX_ROWS = 10_000
# Our security sheet has 8 columns; a real one adds a few of its own. A file wider than this is not
# a security sheet, and a reader pads every row out to the file's width (S1, S2).
MAX_COLUMNS = 64
# The text of all cells of an XLSX together: 10,000 rows of 64 columns of 60 letters.
MAX_CHARACTERS = 40_000_000
MAX_HEADER_LINE_BYTES = 16 * 1024


@dataclass(frozen=True)
class StoredImport:
    user_id: str
    org_id: str
    source: SpreadsheetSource  # a fixed name (`import.csv` or `import.xlsx`), never the client's
    overwrite_ids: dict[str, int]  # the preview's {reference_id: database id}
    expires_at: float
    target: str = "securities"  # the list the file fills (Q209); a commit goes nowhere else


class StoreFull(Exception):
    """Too many previews are waiting (carries no data)."""


class ImportStore:
    """Previews waiting for a commit. Thread-safe: the routes run in a thread pool."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._lock = threading.Lock()
        self._items: dict[str, StoredImport] = {}

    def add(
        self,
        principal: Principal,
        source: SpreadsheetSource,
        overwrite_ids: dict[str, int],
        target: str = "securities",
    ) -> str:
        """Keep a preview; returns its id (unguessable). Raises `StoreFull` at the caps."""
        with self._lock:
            self._drop_expired()
            mine = sum(1 for item in self._items.values() if item.user_id == principal.user_id)
            if mine >= MAX_PREVIEWS_PER_USER or len(self._items) >= MAX_PREVIEWS:
                raise StoreFull
            import_id = secrets.token_urlsafe(24)
            self._items[import_id] = StoredImport(
                user_id=principal.user_id,
                org_id=principal.org_id,
                source=source,
                overwrite_ids=dict(overwrite_ids),
                expires_at=self._now() + PREVIEW_TTL_SECONDS,
                target=target,
            )
            return import_id

    def take(self, principal: Principal, import_id: str) -> StoredImport | None:
        """Remove and return the preview, if it is this person's and has not expired. A second
        `take` of the same id gets None, so one preview commits once."""
        with self._lock:
            self._drop_expired()
            item = self._items.get(import_id)
            if item is None or not self._is_theirs(item, principal):
                return None
            del self._items[import_id]
            return item

    def restore(self, import_id: str, stored: StoredImport) -> None:
        """Put back a preview that `take` removed, when its commit could not start (the ledger
        was busy, S5). It keeps its own expiry, so waiting does not make it last longer. The
        caps are not checked: it only returns a slot it already held."""
        with self._lock:
            self._items[import_id] = stored

    def discard(self, principal: Principal, import_id: str) -> bool:
        return self.take(principal, import_id) is not None

    def __len__(self) -> int:
        with self._lock:
            self._drop_expired()
            return len(self._items)

    @staticmethod
    def _is_theirs(item: StoredImport, principal: Principal) -> bool:
        return item.user_id == principal.user_id and item.org_id == principal.org_id

    def _drop_expired(self) -> None:
        now = self._now()
        for import_id in [i for i, item in self._items.items() if item.expires_at <= now]:
            del self._items[import_id]


class GuardedReader:
    """A `SpreadsheetReader` for an upload from the network: it bounds what the file may unpack
    to, how many rows it may hold, and turns a parser failure into a file-level refusal with a
    code. The desktop's own reader is unchanged. Nothing from the file is ever put in the log or
    the refusal (only the exception type name)."""

    def __init__(self, inner: SpreadsheetReader) -> None:
        self._inner = inner

    def read(self, source: SpreadsheetSource) -> ParsedFile:
        is_xlsx = source.file_name.lower().endswith(".xlsx")
        if is_xlsx:
            refusal = _check_zip(source.data)
            if refusal is not None:
                return refusal
        else:
            if max(source.data.count(b"\n"), source.data.count(b"\r")) > 2 * MAX_ROWS:
                return _refused(
                    ImportMessageCode.FILE_TOO_MANY_ROWS, "The file has too many rows."
                )
            refusal = _check_header_line(source.data)
            if refusal is not None:
                return refusal
        inner = self._inner
        bounded = getattr(inner, "bounded", None)
        if bounded is not None:  # bound the read itself, so a hostile XLSX never gets big
            inner = bounded(ReadLimits(MAX_ROWS, MAX_COLUMNS, MAX_CHARACTERS))
        try:
            parsed = inner.read(source)
        except Exception as exc:  # noqa: BLE001 - a hostile file can break a parser any way it likes
            logger.warning("an uploaded spreadsheet could not be read (%s)", type(exc).__name__)
            return _refused(ImportMessageCode.FILE_UNREADABLE, "The file could not be read.")
        if len(parsed.rows) > MAX_ROWS:  # a reader that cannot bound itself is checked here
            return _refused(ImportMessageCode.FILE_TOO_MANY_ROWS, "The file has too many rows.")
        return parsed


def _refused(code: ImportMessageCode, message: str) -> ParsedFile:
    return ParsedFile(file_error=message, file_error_code=code)


_NON_BLANK = re.compile(rb"\S")
_LINE_END = re.compile(rb"[\r\n]")


def _check_header_line(data: bytes) -> ParsedFile | None:
    """A CSV's first line is the header, and the reader works through every label of it (a
    5 MiB header line cost 6 s of CPU, S2). Refuse one that is too long or has too many
    delimiters before the parser sees it. The line is measured in place, never copied."""
    first = _NON_BLANK.search(data)
    if first is None:
        return None
    start = first.start()
    end_match = _LINE_END.search(data, start)
    end = end_match.start() if end_match else len(data)
    columns = 1 + max(data.count(delimiter, start, end) for delimiter in (b",", b";", b"\t"))
    if end - start > MAX_HEADER_LINE_BYTES or columns > MAX_COLUMNS:
        return _refused(ImportMessageCode.FILE_TOO_MANY_COLUMNS, "The file has too many columns.")
    return None


def _check_zip(data: bytes) -> ParsedFile | None:
    """An XLSX is a zip. Its declared sizes are what a reader will unpack (a reader stops at
    the declared size), so a total over the limit is refused before anything is unpacked."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        return _refused(ImportMessageCode.FILE_UNREADABLE, "The file could not be read.")
    if len(infos) > 1000 or sum(info.file_size for info in infos) > MAX_UNPACKED_BYTES:
        return _refused(ImportMessageCode.FILE_TOO_LARGE, "The file is too large once unpacked.")
    return None
