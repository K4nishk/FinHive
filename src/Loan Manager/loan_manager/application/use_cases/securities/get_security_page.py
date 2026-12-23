from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.dtos.security_dto import SecurityDTO
from loan_manager.application.dtos.security_read_dto import SecurityPageDTO, SecurityPageQueryDTO
from loan_manager.application.interfaces.clock import Clock
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.domain.value_objects.reference_id import DEPOSIT_REFERENCE_PREFIX


def _ref_key(ref: str) -> tuple:
    """`2026_01_999` sorts before `2026_01_1000`. A deposit id's `D` is not part of the year."""
    parts = ref.removeprefix(DEPOSIT_REFERENCE_PREFIX).split("_")
    return tuple(int(p) if p.isdigit() else 0 for p in parts) + (ref,)


def _value(security: SecurityDTO, field: str):
    value = getattr(security, field)
    return value.value if hasattr(value, "value") else value


class GetSecurityPage:
    """One page of the active securities: filter, sort, then cut. One read of the ledger (one
    `GetAllSecurities`), whatever the page size: no query per row. Sorting is in the app, because
    the name and amount columns are encrypted."""

    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._get_all = GetAllSecurities(uow_factory, clock)

    def execute(self, query: SecurityPageQueryDTO) -> SecurityPageDTO:
        securities = self._get_all.execute(query.filters)
        if query.status is not None:
            securities = [x for x in securities if x.status == query.status]
        if query.due_from or query.due_to:
            securities = [
                x
                for x in securities
                if x.due_date is not None
                and (query.due_from is None or x.due_date >= query.due_from)
                and (query.due_to is None or x.due_date <= query.due_to)
            ]
        if query.giving_from or query.giving_to:
            securities = [
                x
                for x in securities
                if (query.giving_from is None or x.giving_date >= query.giving_from)
                and (query.giving_to is None or x.giving_date <= query.giving_to)
            ]

        securities.sort(
            key=lambda x: _ref_key(x.reference_id)
        )  # the tie-break, kept by a stable sort
        if query.sort != "reference_id":
            present = [x for x in securities if _value(x, query.sort) is not None]
            absent = [x for x in securities if _value(x, query.sort) is None]
            present.sort(key=lambda x: _value(x, query.sort), reverse=query.descending)
            securities = present + absent
        elif query.descending:
            securities.reverse()

        start = 0
        if query.after_ref is not None:
            index = next(
                (i for i, x in enumerate(securities) if x.reference_id == query.after_ref), None
            )
            start = index + 1 if index is not None else min(query.after_offset, len(securities))
        window = securities[start : start + query.limit]
        return SecurityPageDTO(
            items=window,
            total=len(securities),
            has_more=start + query.limit < len(securities),
        )
