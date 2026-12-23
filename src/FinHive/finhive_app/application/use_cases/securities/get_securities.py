from __future__ import annotations

from typing import Callable, Optional

from finhive_app.application.dtos.security_dto import SecurityDTO, SecurityFilterDTO
from finhive_app.application.interfaces.clock import Clock, SystemClock


class GetAllSecurities:
    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._uow_factory = uow_factory
        self._clock = clock or SystemClock()

    def execute(self, filters: Optional[SecurityFilterDTO] = None) -> list[SecurityDTO]:
        db_filters = None
        by_months = None

        if filters:
            db_filters = {}
            if filters.borrower_group:
                db_filters["borrower_group"] = filters.borrower_group
            if filters.borrower_name:
                db_filters["borrower_name"] = filters.borrower_name
            if filters.depositor_name:
                db_filters["depositor_name"] = filters.depositor_name
            if filters.depositor_group:
                db_filters["depositor_group"] = filters.depositor_group
            by_months = filters.by_months
            if not db_filters:
                db_filters = None

        with self._uow_factory() as uow:
            securities = self._read(uow, db_filters)

        # Apply by_months filter in Python
        # by_months filter: excludes securities with no due_date; shows securities
        # where due_date.month is a member of the selected set AND
        # due_date.year == current_year.
        # An empty/None selection means no filter (select-none ==
        # no-filter, not select-all).
        if by_months:
            selected_months = set(by_months)
            current_year = self._clock.today().year
            securities = [
                security for security in securities
                if security.due_date is not None
                and security.due_date.month in selected_months
                and security.due_date.year == current_year
            ]

        return [
            SecurityDTO(
                id=security.id,
                reference_id=str(security.reference_id),
                borrower_name=security.borrower_name,
                borrower_group=security.borrower_group,
                depositor_name=security.depositor_name,
                depositor_group=security.depositor_group,
                amount=int(security.amount),
                giving_date=security.giving_date,
                due_period=security.due_period,
                due_date=security.due_date,
                status=security.status,
                is_active=security.is_active,
                created_at=security.created_at,
                updated_at=security.updated_at,
                row_version=security.row_version,
            )
            for security in securities
        ]

    def _read(self, uow, db_filters: dict | None) -> list:
        return uow.securities.get_all_active(db_filters)


class GetAllDeposits(GetAllSecurities):
    """The same read over the Deposits list. It reads `uow.deposits` itself rather than through
    `deposit_uow`, so a module the Ask agent can import never reaches a write path."""

    def _read(self, uow, db_filters: dict | None) -> list:
        return uow.deposits.get_all_active(db_filters)
