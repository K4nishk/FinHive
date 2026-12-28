from __future__ import annotations

from abc import ABC, abstractmethod

from finhive_app.domain.entities.report_setup import ReportSetup, SetupInputs
from finhive_app.domain.value_objects.status import ReportList


class IReportSetupRepository(ABC):
    @abstractmethod
    def get_all(self) -> list[ReportSetup]: ...

    @abstractmethod
    def add(self, list_name: ReportList, name: str, inputs: SetupInputs) -> ReportSetup: ...

    @abstractmethod
    def replace(self, setup_id: int, name: str, inputs: SetupInputs) -> ReportSetup: ...

    @abstractmethod
    def remove(self, setup_id: int) -> bool:
        """False when there is no such setup."""
