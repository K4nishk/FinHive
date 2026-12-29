"""One person's display preferences, and the store that keeps them (wave 3, lane W-P; API-12).

A theme name and a colour for each security status. No name, group or amount, so the store holds
nothing encrypted. The row is the person's own: every call names the `user_id` it is for, and
the API passes the signed-in person's id and nobody else's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

# What the desktop uses today when `data/settings.json` has no `theme` and no `custom_colours`
# (settings_tab.py: `self._settings.get("theme", "dark")`; no custom colour for any status).
DEFAULT_THEME = "dark"
THEMES = ("dark", "light")
# The version of a person who has no row yet. A first PUT names it (`If-Match: "v0"`); a row
# is created at version 1.
NO_ROW_VERSION = 0


@dataclass(frozen=True)
class UserPreferences:
    """`status_colours` maps a status name ("Active") to `{"background", "text", "bold"}`,
    the shape the desktop's `custom_colours` already has. An empty map means "the theme's own"."""

    theme: str | None = DEFAULT_THEME  # None in a saved row: follow the system
    status_colours: dict[str, dict] = field(default_factory=dict)
    row_version: int = NO_ROW_VERSION
    value_size: str | None = None  # None: normal
    heading_size: str | None = None


class IPreferencesStore(Protocol):
    def get(self, user_id: str) -> UserPreferences | None:
        """The person's row, or None when they have never saved one."""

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
        """Write the person's row if it is still at `expected_version` (`NO_ROW_VERSION` for
        "no row yet"); else raise `StaleVersionError(current)`. Returns the row as saved."""
