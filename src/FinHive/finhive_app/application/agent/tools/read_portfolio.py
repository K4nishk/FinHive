"""get_portfolio_summary: top-N borrowers by outstanding exposure (KCH-237).

Exposure is computed ACTIVE + OVERDUE only (PENDING excluded — a security not
yet given is not outstanding exposure yet); status is always derived via
`StatusEngine`, never the persisted `SecurityDTO.status` column, for the same
staleness reason as `read_query_securities.py`.

Securities are grouped by `(borrower_name, borrower_group)` — the same borrower
name can appear in more than one group, and those are kept as separate
aggregates rather than merged, since a group is part of a borrower's
identity in this domain (two securities differing only in `borrower_group` are
not necessarily the same underlying party). Each aggregate is ranked with
`security_ordering.rank_by_amount`, which needs a `reference_id` string to break
ties on; `f"{borrower_name}|{borrower_group}"` is used for that (documented
here since nothing else names it) — it never leaves this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from finhive_app.application.agent.tools.list_scope import per_list
from finhive_app.application.agent.tools.observations import ok
from finhive_app.application.dtos.security_dto import SecurityDTO
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.use_cases.securities.get_securities import GetAllSecurities
from finhive_app.domain.services import security_ordering
from finhive_app.domain.services.status_engine import StatusEngine
from finhive_app.domain.value_objects.status import SecurityStatus

_EXPOSURE_STATUSES = (SecurityStatus.ACTIVE, SecurityStatus.OVERDUE)


@dataclass(frozen=True)
class _BorrowerAggregate:
    """One (borrower_name, borrower_group) group's summed exposure.
    `reference_id` exists only so `security_ordering.rank_by_amount`'s tiebreak
    (ascending by `str(reference_id)`) has something deterministic to sort
    equal-exposure aggregates by — see module docstring."""

    reference_id: str
    borrower_name: str
    borrower_group: str
    amount: Decimal
    ref_ids: tuple[str, ...]


def _group(securities: list[SecurityDTO]) -> list[_BorrowerAggregate]:
    grouped: dict[tuple[str, str], list[SecurityDTO]] = {}
    for security in securities:
        key = (security.borrower_name, security.borrower_group)
        grouped.setdefault(key, []).append(security)
    return [
        _BorrowerAggregate(
            reference_id=f"{name}|{group}",
            borrower_name=name,
            borrower_group=group,
            amount=security_ordering.total_amount(members),
            ref_ids=tuple(sorted(m.reference_id for m in members)),
        )
        for (name, group), members in grouped.items()
    ]


class GetPortfolioSummaryTool:
    def __init__(
        self,
        get_all_securities: GetAllSecurities,
        clock: Clock,
        get_all_deposits: GetAllSecurities | None = None,
    ) -> None:
        self._get_all_securities = get_all_securities
        self._get_all_deposits = get_all_deposits
        self._clock = clock

    def execute(self, args: Any) -> dict[str, Any]:
        return per_list(
            getattr(args, "list", None),
            self._get_all_securities,
            self._get_all_deposits,
            lambda get_all: self._summarise(args, get_all),
        )

    def _summarise(self, args: Any, get_all: GetAllSecurities) -> dict[str, Any]:
        today = self._clock.today()
        securities = get_all.execute()
        exposed = [
            security
            for security in securities
            if StatusEngine.compute(security.giving_date, security.due_date, today)
            in _EXPOSURE_STATUSES
        ]

        aggregates = _group(exposed)
        ranked = security_ordering.rank_by_amount(aggregates, limit=args.limit)

        top = [
            {
                "rank": i,
                "borrower_name": agg.borrower_name,
                "borrower_group": agg.borrower_group,
                "exposure": agg.amount,
                "security_count": len(agg.ref_ids),
                "ref_ids": list(agg.ref_ids),
            }
            for i, agg in enumerate(ranked, start=1)
        ]

        return ok(
            as_of=today.isoformat(),
            total_exposure=security_ordering.total_amount(exposed),
            borrower_count=len(aggregates),
            top=top,
        )
