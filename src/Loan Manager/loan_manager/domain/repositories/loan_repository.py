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
    """An update or replace named a loan that is gone, or is no longer the
    loan the caller read.

    The message is a plain sentence the desktop can show as it is. `key` holds
    what the caller named (a reference id or a database id) for code and logs,
    never row values.
    """

    def __init__(self, key: object) -> None:
        super().__init__(
            "That loan was changed or removed by someone else. Reload and try again."
        )
        self.key = key


class ILoanRepository(ABC):
    @abstractmethod
    def get_by_reference_id(self, ref_id: str) -> Optional[Loan]: ...

    @abstractmethod
    def get_all_active(self, filters: Optional[dict] = None) -> list[Loan]: ...

    def get_all_active_for_update(self) -> list[Loan]:
        """Every active loan, its row held until the transaction ends, for a caller that
        writes back what it computed from them. A store with one writer at a time needs no
        row lock, which is the default."""
        return self.get_all_active()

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
    def update(self, loan: Loan, expected_version: int | None = None) -> Loan:
        """Update the loan stored under `loan.id` and `loan.reference_id`.

        The reference id is the loan's name and update never changes it. It
        must match the stored loan along with the id, so a database id that
        was freed and reused for another loan cannot be written onto. Raises
        LoanNotFoundError when `loan.id` is None, names no row, or names a row
        with a different reference id.

        `expected_version` (Q43, KCH-121): when given, the write lands only if the loan's
        stored `row_version` equals it; otherwise nothing is written and a
        `StaleVersionError` (application layer) carries the stored version.
        """
        ...

    @abstractmethod
    def replace(
        self, reference_id: str, loan: Loan, expected_version: int | None = None
    ) -> Loan:
        """Overwrite the loan holding `reference_id` with `loan`'s details.

        The import's owner-approved overwrite. Raises LoanNotFoundError when
        no loan holds `reference_id`, or when `loan.id` is set and is not that
        loan's id. The caller passes the id the owner approved, so an approval
        never lands on a loan created after it was given.
        """
        ...

    @abstractmethod
    def delete(self, reference_id: str, expected_version: int | None = None) -> None:
        """Delete the loan. `expected_version` (Q43, KCH-121): when given, the delete lands
        only if the stored `row_version` equals it, else a `StaleVersionError`
        (application layer) carries the stored version (0 when the loan is gone)."""
        ...

    @abstractmethod
    def bulk_update_status(self, updates: list[tuple[str, LoanStatus]]) -> None: ...

    def match_keys(self) -> dict[str, tuple]:
        """Every active row by reference id, as what can be compared without decrypting a
        value: (borrower blind index, depositor blind index, giving date, due date). For the
        "also in the other list" mark (Q209)."""
        raise NotImplementedError

    def amounts_of(self, reference_ids: list[str]) -> dict[str, int]:
        """The decrypted amounts of these rows, and of no others."""
        raise NotImplementedError

    @abstractmethod
    def get_unique_values(self, field: str, active_only: bool = True) -> list[str]: ...

    @abstractmethod
    def bulk_update_dates(self, updates: list[dict]) -> None:
        """updates: list of {reference_id, giving_date, due_date}"""
        ...

    @abstractmethod
    def set_inactive(self, reference_id: str) -> None: ...

    @abstractmethod
    def get_value_group_pairs(
        self, field: str, group_field: str | None, active_only: bool = True
    ) -> list[tuple[str, str | None]]:
        """Distinct (value, group) pairs of two columns, in one read. `group_field` None
        gives `(value, None)` pairs. A value under two groups is two pairs."""
        ...
