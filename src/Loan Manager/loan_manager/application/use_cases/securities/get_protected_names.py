from __future__ import annotations

from loan_manager.application.use_cases.reports.get_reports import GetPendingReports
from loan_manager.application.use_cases.securities.get_autocomplete import (
    GetAutocompleteValues,
)
from loan_manager.domain.services.entity_resolver import NAME_FIELDS


class GetProtectedNames:
    """Every borrower/depositor/group name the Ask FinHive tokeniser must
    never let leave in clear (KCH-238R, owner decision D3): the names on
    EVERY security, inactive included, plus every name in a PENDING report
    (a proposed new borrower is not on any security yet).

    Feeds `TokenMap(resolver, protected=...)`. The `EntityResolver` itself
    stays active-only (`BuildEntityResolver`): these names are protected,
    never resolved to as if they were live securities.

    The Deposits list's names are in the ledger too (Q209), so they are protected the same
    way, though Ask FinHive reads no deposit.

    Values are lowercased, like `GetAutocompleteValues`.
    """

    def __init__(
        self,
        get_autocomplete: GetAutocompleteValues,
        get_pending_reports: GetPendingReports,
        get_deposit_autocomplete: GetAutocompleteValues | None = None,
    ) -> None:
        self._get_autocomplete = get_autocomplete
        self._get_pending_reports = get_pending_reports
        self._get_deposit_autocomplete = get_deposit_autocomplete

    def execute(self) -> dict[str, list[str]]:
        names: dict[str, set[str]] = {
            field: set(self._get_autocomplete.execute(field, active_only=False))
            for field in NAME_FIELDS
        }
        if self._get_deposit_autocomplete is not None:
            for field in NAME_FIELDS:
                deposit_names = self._get_deposit_autocomplete.execute(field, active_only=False)
                names[field].update(deposit_names)
        for report in self._get_pending_reports.execute():
            for record in report.records:
                for field in NAME_FIELDS:
                    value = getattr(record, field, None)
                    if value and value.strip():
                        names[field].add(value.lower())
        return {field: sorted(values) for field, values in names.items()}
