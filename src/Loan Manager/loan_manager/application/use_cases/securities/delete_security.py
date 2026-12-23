from __future__ import annotations

from typing import Callable

from loan_manager.application.errors import StaleVersionError
from loan_manager.application.security_errors import (
    SecurityInPendingReport,
    SecurityNotActive,
    SecurityNotFound,
)
from loan_manager.application.write_lock import lock_for_write
from loan_manager.domain.services.reference_id_service import ReferenceIdService


class DeleteSecurity:
    """Delete one security.

    The desktop's call (`execute(ref)`) refuses a security that a pending report names. The API
    passes `expected_version` (If-Match: a stale version is `StaleVersionError`) and
    `allow_pending=True`: a security in a pending report can still be deleted, and the approval
    warns later (R4.3, R5.10). The API also passes `refuse_archived=True` (Q50): an archived
    (paid-off) security is `SecurityNotActive`, like every other write; the desktop never sees one.

    The write lock is taken first, so a delete and a create (which walks the counter to find a
    free id) never interleave.

    A deleted security's reference id is never minted again (R4.1): the counter for its month is
    raised to at least the deleted security's order, so a ledger whose counter lagged (an import
    with explicit ids) cannot hand the id out a second time.
    """

    def __init__(self, uow_factory: Callable, ids: type[ReferenceIdService] = ReferenceIdService):
        """`ids` is the numbering of the list `uow_factory` opens (securities, or deposits)."""
        self._uow_factory = uow_factory
        self._ids = ids

    def execute(
        self,
        reference_id: str,
        expected_version: int | None = None,
        *,
        allow_pending: bool = False,
        refuse_archived: bool = False,
    ) -> None:
        with self._uow_factory() as uow:
            lock_for_write(uow)
            security = uow.securities.get_by_reference_id(reference_id)
            if security is None:
                raise SecurityNotFound(reference_id)

            if expected_version is not None and security.row_version != expected_version:
                raise StaleVersionError(security.row_version)  # a stale client is told so first

            if refuse_archived and not security.is_active:
                raise SecurityNotActive(reference_id)

            if not allow_pending and reference_id in uow.reports.get_pending_reference_ids():
                raise SecurityInPendingReport(reference_id)

            if expected_version is None:
                uow.securities.delete(reference_id)
            else:
                uow.securities.delete(reference_id, expected_version)
            hold_reference_id(uow, reference_id, self._ids)
            uow.commit()


def hold_reference_id(
    uow, reference_id: str, ids: type[ReferenceIdService] = ReferenceIdService
) -> None:
    """Raise the month's counter to at least this id's order, so it is never minted again."""
    try:
        year, month, order = ids.parse(reference_id)
    except ValueError:  # not a minted-style id: no counter to hold
        return
    key = ids.year_month_key(year, month)
    uow.security_meta.raise_last_order(key, order)  # only ever up: a stale read cannot lower it
