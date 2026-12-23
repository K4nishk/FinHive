"""query_securities: filtered aggregate query over securities (KCH-237).

Returns counts and totals, never rows and never names (`GetAllSecurities`'
`SecurityDTO`s never leave this module) — the UI hydrates row detail from the
returned `ref_ids` itself, through its own use cases.

Two guardrails ahead of any query:

1. A `borrower_group`/`depositor_group`/`borrower_name`/`depositor_name`
   value must already be a value
   `resolve_entity` would return for THAT field — checked with a per-field
   known-slug set (`GetAutocompleteValues`), never fuzzy and never across
   fields (a value that is a real `borrower_group` but was passed as
   `depositor_group` is rejected, not silently accepted). `_normalize`
   mirrors `finhive.db.blind_index.normalize` (strip + lowercase) rather
   than importing it: this is an application-layer module and
   `finhive.db` is an infrastructure-adjacent package outside
   `finhive_app` entirely; `test_read_query_securities.py::
   test_normalize_parity_with_blind_index` pins the two in lockstep. This
   also deliberately does NOT reuse `EntityResolver`'s own `_normalize`
   (that one additionally folds `_`/`-` to space for fuzzy matching, a
   different, looser equality than the exact blind-index one this check
   must mirror).
2. `status="paidoff"` is refused outright: a paid-off security is archived to
   `security_history` (CLAUDE.md), invisible to `GetAllSecurities`, so answering with
   a count/total of zero would be a confident lie about a status this tool
   simply cannot see.

Status is always derived via `StatusEngine.compute(giving_date, due_date,
today)` — NEVER `SecurityDTO.status`, which is a persisted column that goes
stale the moment a security is extended or paid off outside a full app restart
(CLAUDE.md; KCH-229 fixed one such staleness bug, this must not reintroduce
another).
"""
from __future__ import annotations

from typing import Any

from finhive_app.application.agent.tools.list_scope import per_list
from finhive_app.application.agent.tools.observations import ErrorCode, error, ok
from finhive_app.application.dtos.security_dto import SecurityFilterDTO
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.use_cases.securities.get_autocomplete import (
    GetAutocompleteValues,
)
from finhive_app.application.use_cases.securities.get_securities import GetAllSecurities
from finhive_app.domain.services import security_ordering
from finhive_app.domain.services.status_engine import StatusEngine
from finhive_app.domain.value_objects.status import SecurityStatus

# F-004: names are checked exactly like groups -- per field, never fuzzy.
_FILTER_FIELDS = ("borrower_group", "depositor_group", "borrower_name", "depositor_name")


def _normalize(value: str) -> str:
    """Mirrors `finhive.db.blind_index.normalize` exactly (strip + lower) —
    see module docstring for why this is a mirror, not an import."""
    return value.strip().lower()


class QuerySecuritiesTool:
    def __init__(
        self,
        get_all_securities: GetAllSecurities,
        get_autocomplete: GetAutocompleteValues,
        clock: Clock,
        deposits: tuple[GetAllSecurities, GetAutocompleteValues] | None = None,
    ) -> None:
        self._securities = (get_all_securities, get_autocomplete)
        self._deposits = deposits
        self._clock = clock

    def execute(self, args: Any) -> dict[str, Any]:
        return per_list(
            getattr(args, "list", None), self._securities, self._deposits, lambda readers: self._query(args, *readers)
        )

    def _query(
        self, args: Any, get_all: GetAllSecurities, get_autocomplete: GetAutocompleteValues
    ) -> dict[str, Any]:
        if args.status == "paidoff":
            return error(
                ErrorCode.UNSUPPORTED_STATUS,
                "paidoff securities are archived to security_history and are not visible to "
                "this tool; a count or total here would be a confident lie",
                "do not report a paidoff figure from this tool; if the user needs "
                "paid-off history, say that it is out of scope for this query",
            )

        for field_name in _FILTER_FIELDS:
            value = getattr(args, field_name)
            if value is None:
                continue
            known = {_normalize(v) for v in get_autocomplete.execute(field_name)}
            if _normalize(value) not in known:
                return error(
                    ErrorCode.UNRESOLVED_ENTITY,
                    f"{value!r} is not a known {field_name}",
                    "call resolve_entity with the user's text, then retry "
                    "query_securities with the exact value it returns",
                    field=field_name,
                    rejected_value=value,
                )

        securities = get_all.execute(
            SecurityFilterDTO(
                borrower_group=args.borrower_group,
                depositor_group=args.depositor_group,
                borrower_name=args.borrower_name,
                depositor_name=args.depositor_name,
            )
        )

        today = self._clock.today()
        matched = [
            security
            for security in securities
            if StatusEngine.compute(security.giving_date, security.due_date, today).value.lower()
            == args.status
        ]

        overdue_securities = [
            security for security in matched
            if StatusEngine.compute(security.giving_date, security.due_date, today)
            == SecurityStatus.OVERDUE
        ]
        overdue_undated = [security for security in overdue_securities if security.due_date is None]
        overdue_dated = [
            security for security in overdue_securities if security.due_date is not None
        ]
        max_days_overdue = (
            max((today - security.due_date).days for security in overdue_dated)
            if overdue_dated
            else None
        )

        payload: dict[str, Any] = {
            "status": args.status,
            "count": len(matched),
            "total_amount": security_ordering.total_amount(matched),
            "overdue": len(overdue_securities),
            "overdue_undated": len(overdue_undated),
            "ref_ids": sorted(security.reference_id for security in matched),
            "max_days_overdue": max_days_overdue,
        }
        if overdue_undated:
            payload["notes"] = [
                f"{len(overdue_undated)} overdue securities have no due date agreed; "
                "excluded from max_days_overdue"
            ]
        return ok(**payload)
