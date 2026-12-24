from abc import ABC, abstractmethod
from datetime import datetime

from finhive_app.domain.entities.report import Report
from finhive_app.domain.value_objects.status import CalculationMode, ReportStatus


class DuplicateReportIdError(Exception):
    """An INSERT hit the unique report_id: another writer minted the same one. Carries the id,
    never row values. The unit of work is spoilt; the caller starts again with a new one."""

    def __init__(self, report_id: str) -> None:
        super().__init__(report_id)
        self.report_id = report_id


class ReportGoneError(Exception):
    """A decision (approve, reject, revert) found no report to write: it was deleted (by the
    owner or by its expiry) after it was read. Carries the report id only. The caller's unit of
    work rolls back, so nothing of the decision lands (lane DEL)."""

    def __init__(self, report_id: str) -> None:
        super().__init__("The report is no longer there.")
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

    # Each decision also sets `decided_at` (= `at`, default now in UTC) and `expires_at` (Q121),
    # and raises `ReportGoneError` when the report is no longer there.
    @abstractmethod
    def mark_approved(self, report_id: str, at: datetime | None = None) -> None: ...

    @abstractmethod
    def mark_declined(self, report_id: str, at: datetime | None = None) -> None: ...

    @abstractmethod
    def mark_reverted(self, report_id: str, at: datetime | None = None) -> None: ...

    @abstractmethod
    def delete(self, report_id: str, expected_version: int) -> bool:
        """Delete the report and its records when its version is `expected_version`; False
        when there is no such report."""
        ...

    @abstractmethod
    def expired_report_ids(self, now: datetime) -> list[str]: ...

    @abstractmethod
    def delete_if_expired(self, report_id: str, now: datetime) -> bool: ...

    @abstractmethod
    def get_pending_reference_ids(self, mode: CalculationMode | None = None) -> set[str]:
        """The reference ids in the reports that wait (of one mode, or of any)."""
        ...

    @abstractmethod
    def assign_reference_id(self, record_id: int, ref_id: str) -> None: ...
