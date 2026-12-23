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

from finhive_app.application.agent.tools.observations import ErrorCode, error, ok
from finhive_app.application.use_cases.securities.get_securities import GetAllSecurities
from finhive_app.domain.services.report_figures import work_out
from finhive_app.domain.value_objects.status import ExtensionPeriodUnit, ReportList

_TWO_PLACES = Decimal("0.01")


class CalculateInterestTool:
    def __init__(
        self,
        get_all_securities: GetAllSecurities,
        get_all_deposits: GetAllSecurities | None = None,
    ) -> None:
        self._get_all_securities = get_all_securities
        self._get_all_deposits = get_all_deposits

    def execute(self, args: Any) -> dict[str, Any]:
        chosen = getattr(args, "list", None)
        if self._get_all_deposits is None or chosen == "security_list":
            return self._security(args)
        if chosen == "deposit_list":
            return self._deposit(args)
        # No list named: the same reference_id may be in both, as two separate answers.
        security, deposit = self._security(args), self._deposit(args)
        if not deposit["ok"]:
            return security
        if not security["ok"]:
            return ok(deposit_list=deposit)
        return ok(security_list=security, deposit_list=deposit)

    def _security(self, args: Any) -> dict[str, Any]:
        return self._calculate(args, self._get_all_securities, ReportList.SECURITIES)

    def _deposit(self, args: Any) -> dict[str, Any]:
        return self._calculate(args, self._get_all_deposits, ReportList.DEPOSITS)

    def _calculate(
        self, args: Any, get_all: GetAllSecurities, list_name: ReportList
    ) -> dict[str, Any]:
        securities = get_all.execute()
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

        interest = work_out(
            list_name,
            security.amount,
            args.rate,
            Decimal("0"),
            args.months,
            ExtensionPeriodUnit.MONTHS,
            tds_flag=False,
        ).interest
        principal = Decimal(security.amount).quantize(_TWO_PLACES)
        rate_percent = args.rate.quantize(_TWO_PLACES)

        return ok(
            ref_id=args.ref_id,
            principal=principal,
            rate_percent=rate_percent,
            months=args.months,
            interest=interest,
            basis="amount×rate×months/1200"
            + (", to the nearest rupee" if list_name is ReportList.DEPOSITS else ""),
        )
