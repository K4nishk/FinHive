from abc import ABC, abstractmethod
from datetime import datetime

from loan_manager.domain.entities.report import Report
from loan_manager.domain.value_objects.status import ReportStatus


class DuplicateReportIdError(Exception):
    """An INSERT hit the unique report_id: another writer minted the same one. Carries the id,
    never row values. The unit of work is spoilt; the caller starts again with a new one."""

    def __init__(self, report_id: str) -> None:
        super().__init__(report_id)
        self.report_id = report_id


class IReportRepository(ABC):
    @abstractmethod
    def get_by_report_id(self, report_id: str) -> Report | None: ...

    @abstractmethod
    def get_all_pending(self) -> list[Report]: ...

    @abstractmethod
    def get_recent_approved(self, limit: int) -> list[Report]: ...

    @abstractmethod
    def get_page_by_status(
        self, status: ReportStatus | None, limit: int, after: tuple[datetime, int] | None = None
    ) -> list[Report]:
        """Reports in one status (every status when None), newest first (updated_at, then id),
        starting after the
        (updated_at, id) key `after`. Read-only; used by the API list endpoints."""
        ...

    @abstractmethod
    def save(self, report: Report) -> Report: ...

    @abstractmethod
    def mark_approved(self, report_id: str) -> None: ...

    @abstractmethod
    def mark_declined(self, report_id: str) -> None: ...

    @abstractmethod
    def mark_reverted(self, report_id: str) -> None: ...

    @abstractmethod
    def get_pending_reference_ids(self) -> set[str]: ...

    @abstractmethod
    def assign_reference_id(self, record_id: int, ref_id: str) -> None: ...
