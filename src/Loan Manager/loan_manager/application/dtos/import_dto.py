from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class ImportPreviewDTO(BaseModel):
    total_new: int
    total_overwrite: int
    sample_overwrite_ids: list[str]
    file_path: str
    # Rows that will be skipped, and why ("Line 4: amount '12.5' has paise ...").
    total_invalid: int = 0
    problems: list[str] = Field(default_factory=list)
    # Non-blocking: how dates were read, legacy ids replaced, blank giving dates.
    notes: list[str] = Field(default_factory=list)
    column_map: dict[str, str] = Field(default_factory=dict)  # file header -> field
    ignored_columns: list[str] = Field(default_factory=list)
    # Set when the file as a whole cannot be imported (no header line, ...).
    file_error: Optional[str] = None


class ImportResultDTO(BaseModel):
    inserted: int
    updated: int
    skipped: int
    errors: list[str]
    # True when a failed save undid the whole import, so nothing was written.
    rolled_back: bool = False
