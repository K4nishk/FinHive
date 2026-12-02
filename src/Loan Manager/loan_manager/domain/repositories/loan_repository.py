from abc import ABC, abstractmethod
from typing import Optional

from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.value_objects.status import LoanStatus


class DuplicateReferenceIdError(Exception):
    """An INSERT hit the unique reference_id. Carries the id, never row values."""

    def __init__(self, reference_id: str) -> None:
        super().__init__(reference_id)
        self.reference_id = reference_id


class LoanNotFoundError(Exception):
    """An update or replace named a loan that does not exist.

    Carries the key it was given (a reference id or a database id), never row
    values.
    """

    def __init__(self, key: object) -> None:
        super().__init__(str(key))
        self.key = key


class ILoanRepository(ABC):
    @abstractmethod
    def get_by_reference_id(self, ref_id: str) -> Optional[Loan]: ...

    @abstractmethod
    def get_all_active(self, filters: Optional[dict] = None) -> list[Loan]: ...

    @abstractmethod
    def add(self, loan: Loan) -> Loan:
        """Insert a new loan. Never updates.

        Raises DuplicateReferenceIdError when the reference id is already
        taken, whether the row was committed before this call or another
        writer's INSERT wins the race for it. Only that INSERT is rolled
        back, so the unit of work stays usable and the caller may mint a new
        id and try again.
        """
        ...

    @abstractmethod
    def update(self, loan: Loan) -> Loan:
        """Update the loan whose database id is `loan.id`.

        Raises LoanNotFoundError when `loan.id` is None or names no row. The
        reference id is not a key here: it is written as a plain field and a
        clash with another loan surfaces as DuplicateReferenceIdError.
        """
        ...

    @abstractmethod
    def replace(self, reference_id: str, loan: Loan) -> Loan:
        """Overwrite the loan holding `reference_id` with `loan`'s details.

        The import's owner-approved overwrite. Raises LoanNotFoundError when
        no loan holds `reference_id`, or when `loan.id` is set and is not that
        loan's id, so a stale approval can never land on another row.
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
