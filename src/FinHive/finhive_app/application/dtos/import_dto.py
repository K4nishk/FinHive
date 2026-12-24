from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from finhive_app.application.interfaces.spreadsheet import ImportMessage


class ImportPreviewDTO(BaseModel):
    total_new: int
    total_overwrite: int
    sample_overwrite_ids: list[str]
    file_path: str
    # Every row shown as an overwrite: reference id -> the database id of the
    # security the owner saw. Hand it back to `ImportSecurities.commit` as
    # `approved_overwrites`, so the commit replaces those securities and no others.
    overwrite_ids: dict[str, int] = Field(default_factory=dict)
    # Rows that will be skipped, and why ("Line 4: amount '12.5' has paise ...").
    total_invalid: int = 0
    problems: list[str] = Field(default_factory=list)
    # Non-blocking: how dates were read, legacy ids replaced, blank giving dates.
    notes: list[str] = Field(default_factory=list)
    column_map: dict[str, str] = Field(default_factory=dict)  # file header -> field
    ignored_columns: list[str] = Field(default_factory=list)
    # Set when the file as a whole cannot be imported (no header line, ...).
    file_error: Optional[str] = None
    # The same messages with a code, line and field, for the HTTP API.
    # The string lists above stay as they are for the desktop.
    problem_items: list[ImportMessage] = Field(default_factory=list)
    note_items: list[ImportMessage] = Field(default_factory=list)
    error_items: list[ImportMessage] = Field(default_factory=list)  # the file error
    # Rows that will be imported but look like a mistake, one item per row.
    warning_items: list[ImportMessage] = Field(default_factory=list)


class ImportResultDTO(BaseModel):
    inserted: int
    updated: int
    skipped: int
    errors: list[str]
    error_items: list[ImportMessage] = Field(default_factory=list)
    # True when a failed save undid the whole import, so nothing was written.
    rolled_back: bool = False
    # The API's import (W-I, R6.4): rows that replace a security are not applied. They wait in ONE
    # REPLACE report for the owner: `queued` rows, in the report `report_id`.
    queued: int = 0
    report_id: Optional[str] = None
