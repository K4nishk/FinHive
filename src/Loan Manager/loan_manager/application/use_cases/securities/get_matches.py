from __future__ import annotations

from collections.abc import Callable


class GetMatches:
    """Which rows of each list have a twin in the other (Q209): borrower, depositor, amount,
    giving date and due date all equal. Worked out on every read and stored nowhere, so it
    links nothing: an edit of one row changes only that row.

    Names are compared by their blind indexes and dates as they are stored, so no name is
    decrypted. Amounts have no index (by design), so only the rows that already agree on the
    other four have theirs decrypted."""

    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self) -> tuple[list[str], list[str]]:
        """(reference ids of the securities, of the deposits) that have a twin, sorted."""
        with self._uow_factory() as uow:
            securities = uow.securities.match_keys()
            deposits = uow.deposits.match_keys()
            shared = set(securities.values()) & set(deposits.values())
            security_refs = [ref for ref, key in securities.items() if key in shared]
            deposit_refs = [ref for ref, key in deposits.items() if key in shared]
            security_amounts = uow.securities.amounts_of(security_refs)
            deposit_amounts = uow.deposits.amounts_of(deposit_refs)
        here = {(securities[ref], amount) for ref, amount in security_amounts.items()}
        there = {(deposits[ref], amount) for ref, amount in deposit_amounts.items()}
        both = here & there
        return (
            sorted(r for r, a in security_amounts.items() if (securities[r], a) in both),
            sorted(r for r, a in deposit_amounts.items() if (deposits[r], a) in both),
        )
