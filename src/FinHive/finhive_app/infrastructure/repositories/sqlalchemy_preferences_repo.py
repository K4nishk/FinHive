"""`user_preferences` rows (wave 3, lane W-P; Alembic 0008). One session per call."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finhive_app.application.errors import StaleVersionError
from finhive_app.application.interfaces.preferences_store import (
    NO_ROW_VERSION,
    UserPreferences,
)
from finhive_app.infrastructure.database.models import UserPreferencesModel
from finhive_app.infrastructure.database.versioning import compare_and_swap


def _to_entity(row: UserPreferencesModel) -> UserPreferences:
    return UserPreferences(
        theme=row.theme,
        status_colours=dict(row.status_colours or {}),
        row_version=row.row_version,
        value_size=row.value_size,
        heading_size=row.heading_size,
    )


class SqlAlchemyPreferencesStore:
    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def get(self, user_id: str) -> UserPreferences | None:
        session = self._session_factory()
        try:
            row = session.get(UserPreferencesModel, user_id)
            return None if row is None else _to_entity(row)
        finally:
            session.close()

    def save(
        self,
        user_id: str,
        theme: str | None,
        status_colours: dict[str, dict],
        expected_version: int,
        *,
        value_size: str | None = None,
        heading_size: str | None = None,
    ) -> UserPreferences:
        session = self._session_factory()
        try:
            row = session.get(UserPreferencesModel, user_id)
            if row is None:
                if expected_version != NO_ROW_VERSION:
                    # The client holds a version of a row that is gone: nothing to match.
                    raise StaleVersionError(NO_ROW_VERSION)
                session.add(
                    UserPreferencesModel(
                        user_id=user_id,
                        theme=theme,
                        status_colours=status_colours,
                        value_size=value_size,
                        heading_size=heading_size,
                        updated_at=datetime.now(),
                    )
                )
                try:
                    session.flush()
                except IntegrityError:
                    # Two first saves raced; the other one won. Report the version it made.
                    session.rollback()
                    winner = session.get(UserPreferencesModel, user_id)
                    raise StaleVersionError(
                        NO_ROW_VERSION if winner is None else winner.row_version
                    ) from None
            else:

                def apply() -> None:
                    row.theme = theme
                    row.status_colours = status_colours
                    row.value_size = value_size
                    row.heading_size = heading_size
                    row.updated_at = datetime.now()

                compare_and_swap(session, row, expected_version, apply)
            session.commit()
            saved = session.get(UserPreferencesModel, user_id)
            assert saved is not None  # just written in this transaction
            return _to_entity(saved)
        finally:
            session.close()

