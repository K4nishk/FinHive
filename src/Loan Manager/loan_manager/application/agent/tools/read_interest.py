"""calculate_interest: deterministic interest arithmetic (KCH-237).

A thin wrapper over `InterestCalculator.calculate` — the model must never
compute interest itself (CLAUDE.md: `(amount * rate * months) / 1200`, and
`giving_date` never enters this or any time calculation; only `args.months`,
supplied by the caller, is used).

DEBT: there is no read-by-ref use case, so this scans every active security via
`GetAllSecurities` to find `ref_id` — fine at MVP1.1's security-book size, wrong at
scale. Flagged in the accepted plan, not this issue's scope to fix.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from loan_manager.application.agent.tools.observations import ErrorCode, error, ok
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.domain.services.interest_calculator import InterestCalculator
from loan_manager.domain.value_objects.status import ExtensionPeriodUnit

_TWO_PLACES = Decimal("0.01")


class CalculateInterestTool:
    def __init__(self, get_all_securities: GetAllSecurities) -> None:
        self._get_all_securities = get_all_securities

    def execute(self, args: Any) -> dict[str, Any]:
        securities = self._get_all_securities.execute()
        security = next(
            (security for security in securities if security.reference_id == args.ref_id), None
        )
        if security is None:
            return error(
                ErrorCode.REF_ID_NOT_FOUND,
                f"no active security found for reference_id {args.ref_id!r}",
                "confirm the reference_id with the user, or use query_securities/"
                "resolve_entity to find the correct one",
                ref_id=args.ref_id,
            )

        interest = InterestCalculator.calculate(
            security.amount, args.rate, args.months, ExtensionPeriodUnit.MONTHS
        )
        principal = Decimal(security.amount).quantize(_TWO_PLACES)
        rate_percent = args.rate.quantize(_TWO_PLACES)

        return ok(
            ref_id=args.ref_id,
            principal=principal,
            rate_percent=rate_percent,
            months=args.months,
            interest=interest,
            basis="amount×rate×months/1200",
        )
