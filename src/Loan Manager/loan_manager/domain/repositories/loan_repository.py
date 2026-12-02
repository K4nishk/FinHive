from abc import ABC, abstractmethod
from typing import Optional

from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.value_objects.status import LoanStatus


class DuplicateReferenceIdError(Exception):
    """An INSERT hit the unique reference_id. Carries the id, never row values."""

    def __init__(self, reference_id: str) -> None:
        super().__init__(reference_id)
        self.reference_id = reference_id


class ILoanRepository(ABC):
    @abstractmethod
    def get_by_reference_id(self, ref_id: str) -> Optional[Loan]: ...

    @abstractmethod
    def get_all_active(self, filters: Optional[dict] = None) -> list[Loan]: ...

    @abstractmethod
    def save(self, loan: Loan) -> Loan:
        """Upsert by reference_id.

        Raises DuplicateReferenceIdError when an INSERT loses a race on the
        unique reference_id. Only that flush is rolled back, so the unit of
        work stays usable and the caller may mint a new id and try again.
        """
        ...

    @abstractmethod
    def delete(self, reference_id: str) -> None: ...

    @abstractmethod
    def bulk_update_status(self, updates: list[tuple[str, LoanStatus]]) -> None: ...

    @abstractmethod
    def get_unique_values(self, field: str, active_only: bool = True) -> list[str]: ...

    @abstractmethod
    def bulk_update_dates(self, updates: list[dict]) -> None:
        """updates: list of {reference_id, giving_date, due_date}"""
        ...

    @abstractmethod
    def set_inactive(self, reference_id: str) -> None: ...
