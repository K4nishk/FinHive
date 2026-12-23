"""`row_version`: the bump for a bulk update, and compare-and-swap for a single row
(wave 3, lane W0; KCH-121, decision Q43).

Every write path raises a row's `row_version` by 1:

- An ORM update (set attributes, flush) is raised by the mapper itself: `securities`, `reports`,
  `report_records` and `user_preferences` declare `version_id_col`, so the UPDATE is
  `SET ..., row_version = <old> + 1 WHERE id = ? AND row_version = <old>`.
- A bulk `Query.update()` does not go through the mapper, so `checked_update`
  (`blind_index_sync.py`, the one gate every bulk update passes) calls `with_version_bump`
  below to add `row_version = row_version + 1` to its values.

`compare_and_swap` is for a write that must not land on a row someone else changed: the
caller names the version it read, and the write is refused (`StaleVersionError`) when the
stored one has moved on. No SQLAlchemy type appears in the error.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from loan_manager.application.errors import StaleVersionError

VERSION_COLUMN = "row_version"

# `StaleVersionError.current_version` when the row is gone: no stored version is ever 0, so a
# client that reloads finds nothing to reload (a 404), not a conflict it can retry.
ROW_GONE = 0


def with_version_bump(query: Any, values: dict) -> dict:
    """`values` plus `row_version = row_version + 1` when the query's model has a version
    column. A caller that sets `row_version` itself is refused: the bump is not a choice."""
    if VERSION_COLUMN in values:
        raise ValueError("a bulk update must not set row_version; the bump is added for it")
    entity = query.column_descriptions[0].get("entity") if query.column_descriptions else None
    column = getattr(entity, VERSION_COLUMN, None)
    if column is None:
        return values
    return {**values, VERSION_COLUMN: column + 1}


def compare_and_swap(
    session: Session, model: Any, expected_version: int, apply: Callable[[], None]
) -> None:
    """Run `apply` (which sets attributes on the loaded `model`) and flush it, only when the
    stored version equals `expected_version`; else raise `StaleVersionError(current)`.

    Two checks, so both a stale read and a lost race are caught: the loaded row's version is
    compared first, and the UPDATE itself is guarded by `version_id_col`
    (`WHERE row_version = <loaded>`), which refuses a row another writer committed to between
    this read and this write. A refused write rolls the session back, as a stale write must
    leave nothing behind, and the current version is read again for the error.
    """
    current = getattr(model, VERSION_COLUMN)
    if current != expected_version:
        raise StaleVersionError(current)
    state = inspect(model)
    entity = type(model)
    key = state.identity
    apply()
    try:
        session.flush()
    except StaleDataError:
        session.rollback()
        columns = inspect(entity).primary_key
        fresh = session.execute(
            select(getattr(entity, VERSION_COLUMN)).where(
                *(col == value for col, value in zip(columns, key or (), strict=True))
            )
        ).scalar_one_or_none()
        raise StaleVersionError(ROW_GONE if fresh is None else fresh) from None


def compare_and_delete(session: Session, model: Any, expected_version: int) -> None:
    """Delete the loaded `model` and flush, only when its stored version equals
    `expected_version`; else raise `StaleVersionError(current)`. The same two checks as
    `compare_and_swap`: the loaded version first, then the DELETE itself, which the mapper
    guards with `WHERE row_version = <loaded>`. A refused delete rolls the session back."""
    current = getattr(model, VERSION_COLUMN)
    if current != expected_version:
        raise StaleVersionError(current)
    key = inspect(model).identity
    entity = type(model)
    session.delete(model)
    try:
        session.flush()
    except StaleDataError:
        session.rollback()
        columns = inspect(entity).primary_key
        fresh = session.execute(
            select(getattr(entity, VERSION_COLUMN)).where(
                *(col == value for col, value in zip(columns, key or (), strict=True))
            )
        ).scalar_one_or_none()
        raise StaleVersionError(ROW_GONE if fresh is None else fresh) from None
