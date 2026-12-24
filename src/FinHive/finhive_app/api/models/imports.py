"""Request and response models of the import routes (wave 3, lane W-I; R6.3 to R6.5).

The preview and the commit answer with CODES, a line number and a field name. They never carry a
cell's text, a name, a group or an amount, not even in an error: the file is client data and
may hold anything, so the only words in a response are ours.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from finhive_app.api.models.common import PendingApproval
from finhive_app.application.interfaces.spreadsheet import ImportMessage, ImportMessageCode

# A file of thousands of bad rows must not make a response of thousands of lines: the counts
# are exact, the lists show the first rows only (`*_truncated` says so).
MAX_ITEMS = 200


class ImportItem(BaseModel):
    """One thing about one row (or the whole file): what, where, in which field."""

    code: ImportMessageCode
    line: int | None = Field(default=None, description="The line in the file (the header is 1)")
    field: str | None = Field(default=None, description="One of our field names, never a header")


class ImportWarning(ImportItem):
    """A row that WILL be imported, but looks like a mistake."""

    reference_id: str | None = Field(
        default=None, description="The entry of this list the warning is about, if it is one"
    )
    other_line: int | None = Field(
        default=None, description="The other line of the file the row repeats, if it is one"
    )


def to_warnings(messages: list[ImportMessage]) -> list[ImportWarning]:
    return [
        ImportWarning(
            code=m.code,
            line=m.line,
            field=m.field,
            reference_id=m.reference_id,
            other_line=m.other_line,
        )
        for m in messages[:MAX_ITEMS]
    ]


def to_items(messages: list[ImportMessage]) -> list[ImportItem]:
    return [ImportItem(code=m.code, line=m.line, field=m.field) for m in messages[:MAX_ITEMS]]


class ImportPreview(BaseModel):
    """What the file would do. Nothing has been written."""

    total_new: int = Field(description="Rows that add a security; applied at once on commit")
    total_replace: int = Field(
        description="Rows that name a security that exists; on commit they wait for the owner"
    )
    replace_sample: list[str] = Field(description="Up to 10 reference ids the file would replace")
    total_invalid: int = Field(
        description="Rows that will be skipped, with the reason in `problems`"
    )
    problems: list[ImportItem]
    problems_truncated: bool
    notes: list[ImportItem]
    warnings: list[ImportWarning] = Field(
        description="Rows that look like a mistake; commit still imports them. The first 200"
    )
    total_warnings: int = Field(description="How many warnings there are in all")
    columns_read: list[str] = Field(description="Our field names the file's columns were read as")
    ignored_columns: int = Field(description="How many columns were not recognised")


ImportTarget = Literal["securities", "deposits"]


class ImportCreated(BaseModel):
    import_id: str = Field(description="Hand it to `/commit` or `DELETE`; valid for `expires_in`")
    expires_in: int = Field(description="Seconds the preview waits in memory before it is dropped")
    target: ImportTarget = Field(description="The list the file fills; commit goes there only")
    preview: ImportPreview


class ImportCommitApplied(BaseModel):
    """The import is done: every row that passed was added."""

    inserted: int
    queued: int = 0
    skipped: int
    skipped_items: list[ImportItem]
    skipped_truncated: bool


class ImportCommitAccepted(PendingApproval):
    """The new rows were added; the rows that replace a security wait in the approval queue."""

    inserted: int
    queued: int
    skipped: int
    skipped_items: list[ImportItem]
    skipped_truncated: bool
