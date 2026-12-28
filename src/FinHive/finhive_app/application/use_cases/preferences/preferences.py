"""Read and replace the signed-in person's preferences (wave 3, lane W-P; API-12, R9).

Two small use cases over `IPreferencesStore`. A person with no row reads the defaults the
desktop uses today, at version 0. The caller passes its own `user_id`: there is no way to
name another person's row through these.
"""

from __future__ import annotations

from finhive_app.application.interfaces.preferences_store import (
    DEFAULT_THEME,
    NO_ROW_VERSION,
    IPreferencesStore,
    UserPreferences,
)


class GetMyPreferences:
    def __init__(self, store: IPreferencesStore) -> None:
        self._store = store

    def execute(self, user_id: str) -> UserPreferences:
        stored = self._store.get(user_id)
        if stored is None:
            return UserPreferences(DEFAULT_THEME, {}, NO_ROW_VERSION)
        return stored


class ReplaceMyPreferences:
    """Replaces the whole row (theme and every colour), as the desktop's Settings tab saves
    both together. Raises `StaleVersionError` when `expected_version` is not the stored one."""

    def __init__(self, store: IPreferencesStore) -> None:
        self._store = store

    def execute(
        self,
        user_id: str,
        theme: str | None,
        status_colours: dict[str, dict],
        expected_version: int,
        *,
        value_size: str | None = None,
        heading_size: str | None = None,
    ) -> UserPreferences:
        return self._store.save(
            user_id,
            theme,
            status_colours,
            expected_version,
            value_size=value_size,
            heading_size=heading_size,
        )
