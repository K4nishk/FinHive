from __future__ import annotations

from collections.abc import Callable


class GetAutocompleteValues:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, field: str, active_only: bool = True) -> list[str]:
        """Returns unique non-null lowercase values for the given field from
        active securities (every security, inactive included, with `active_only=False`
        -- KCH-238R `GetProtectedNames`).

        Propagates `DataUnreadableError` rather than swallowing it: a caller
        that cannot decrypt the ledger needs to say so, not render an
        empty dropdown that looks like "you have no borrowers yet".
        """
        with self._uow_factory() as uow:
            values = self._repository(uow).get_unique_values(field, active_only=active_only)
        return [v.lower() for v in values if v]

    def _repository(self, uow):
        return uow.securities


class GetDepositAutocompleteValues(GetAutocompleteValues):
    """The same look-up over the Deposits list, with no write path behind it (see
    `GetAllDeposits`)."""

    def _repository(self, uow):
        return uow.deposits
