from __future__ import annotations

from typing import Callable

from loan_manager.application.loan_errors import LoanInPendingReport, LoanNotFound
from loan_manager.domain.services.reference_id_service import ReferenceIdService


class DeleteLoan:
    """Delete one loan.

    The desktop's call (`execute(ref)`) refuses a loan that a pending report names. The API
    passes `expected_version` (If-Match: a stale version is `StaleVersionError`) and
    `allow_pending=True`: a loan in a pending report can still be deleted, and the approval
    warns later (R4.3, R5.10).

    A deleted loan's reference id is never minted again (R4.1): the counter for its month is
    raised to at least the deleted loan's order, so a ledger whose counter lagged (an import
    with explicit ids) cannot hand the id out a second time.
    """

    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(
        self,
        reference_id: str,
        expected_version: int | None = None,
        *,
        allow_pending: bool = False,
    ) -> None:
        with self._uow_factory() as uow:
            loan = uow.loans.get_by_reference_id(reference_id)
            if loan is None:
                raise LoanNotFound(reference_id)

            if not allow_pending and reference_id in uow.reports.get_pending_reference_ids():
                raise LoanInPendingReport(reference_id)

            if expected_version is None:
                uow.loans.delete(reference_id)
            else:
                uow.loans.delete(reference_id, expected_version)
            hold_reference_id(uow, reference_id)
            uow.commit()


def hold_reference_id(uow, reference_id: str) -> None:
    """Raise the month's counter to at least this id's order, so it is never minted again."""
    try:
        year, month, order = ReferenceIdService.parse(reference_id)
    except ValueError:  # not a minted-style id: no counter to hold
        return
    key = ReferenceIdService.year_month_key(year, month)
    last = uow.loan_meta.get_last_order(key)
    if last is None or last < order:
        uow.loan_meta.set_last_order(key, order)
