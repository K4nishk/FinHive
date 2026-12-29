from __future__ import annotations

from abc import ABC, abstractmethod

from finhive_app.domain.entities.person_pan import PanEvent, PersonPan


class IPersonPanRepository(ABC):
    @abstractmethod
    def get_all(self) -> list[PersonPan]: ...

    @abstractmethod
    def get(self, person_id: int) -> PersonPan | None: ...

    @abstractmethod
    def add(self, name: str, pan: str) -> PersonPan: ...

    @abstractmethod
    def change(self, person_id: int, pan: str, expected_version: int) -> PersonPan:
        """Raises `StaleVersionError` when the row is not at `expected_version`."""

    @abstractmethod
    def remove(self, person_id: int, expected_version: int) -> None:
        """Raises `StaleVersionError` when the row is not at `expected_version`."""

    @abstractmethod
    def record(self, event: PanEvent) -> None: ...

    @abstractmethod
    def recent_events(self, limit: int) -> list[PanEvent]:
        """Newest first."""
