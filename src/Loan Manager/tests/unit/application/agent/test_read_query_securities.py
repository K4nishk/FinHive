"""Unit tests for loan_manager.application.agent.tools.read_query_securities (KCH-237)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from loan_manager.application.agent.tools.read_query_securities import (
    QuerySecuritiesTool,
    _normalize,
)
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.use_cases.securities.get_autocomplete import (
    GetAutocompleteValues,
)
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.domain.value_objects.status import SecurityStatus

from finhive.db import blind_index

from .conftest import make_security, uow_factory_for

_TODAY = date(2026, 6, 1)


@dataclass(frozen=True)
class _Args:
    status: str
    borrower_group: str | None = None
    depositor_group: str | None = None
    borrower_name: str | None = None
    depositor_name: str | None = None


def _build(securities):
    clock = FixedClock(_TODAY)
    get_all_securities = GetAllSecurities(uow_factory_for(securities), clock=clock)
    get_autocomplete = GetAutocompleteValues(uow_factory_for(securities))
    return QuerySecuritiesTool(get_all_securities, get_autocomplete, clock)


def _active_security(**overrides):
    defaults = dict(
        status=SecurityStatus.ACTIVE, giving_date=date(2026, 1, 1), due_date=date(2026, 12, 31)
    )
    defaults.update(overrides)
    return make_security(**defaults)


def test_unresolved_borrower_group_returns_resolve_first_error_not_zero() -> None:
    securities = [_active_security(borrower_group="sharma")]
    tool = _build(securities)
    result = tool.execute(_Args(status="active", borrower_group="sharma group"))
    assert result["ok"] is False
    assert result["error"]["code"] == "UNRESOLVED_ENTITY"
    assert result["error"]["field"] == "borrower_group"
    assert result["error"]["rejected_value"] == "sharma group"
    # Never a lying zero-count success on an unresolved slug.
    assert "count" not in result


def test_unresolved_depositor_group_returns_resolve_first_error() -> None:
    securities = [_active_security(depositor_group="chennai")]
    tool = _build(securities)
    result = tool.execute(_Args(status="active", depositor_group="chennai circle"))
    assert result["ok"] is False
    assert result["error"]["code"] == "UNRESOLVED_ENTITY"
    assert result["error"]["field"] == "depositor_group"
    assert result["error"]["rejected_value"] == "chennai circle"


def test_group_from_wrong_field_rejected() -> None:
    """"sharma" is a real borrower_group but never a depositor_group — the
    known-slug check is per-field, never a union of every name field."""
    securities = [_active_security(borrower_group="sharma", depositor_group="mumbai")]
    tool = _build(securities)
    result = tool.execute(_Args(status="active", depositor_group="sharma"))
    assert result["ok"] is False
    assert result["error"]["code"] == "UNRESOLVED_ENTITY"
    assert result["error"]["field"] == "depositor_group"


def test_known_group_case_insensitive_accepted() -> None:
    securities = [_active_security(borrower_group="sharma")]
    tool = _build(securities)
    result = tool.execute(_Args(status="active", borrower_group="SHARMA"))
    assert result["ok"] is True
    assert result["count"] == 1


def test_undated_security_counted_in_overdue_not_in_max_days() -> None:
    dated_overdue = _active_security(due_date=date(2026, 3, 1))  # 92 days overdue at _TODAY
    undated_overdue = _active_security(due_date=None)  # giving_date past, no due_date -> OVERDUE
    tool = _build([dated_overdue, undated_overdue])
    result = tool.execute(_Args(status="overdue"))
    assert result["count"] == 2
    assert result["overdue"] == 2
    assert result["overdue_undated"] == 1
    assert result["max_days_overdue"] == 92


def test_undated_note_present() -> None:
    dated_overdue = _active_security(due_date=date(2026, 3, 1))
    undated_overdue = _active_security(due_date=None)
    tool = _build([dated_overdue, undated_overdue])
    result = tool.execute(_Args(status="overdue"))
    assert result["notes"] == [
        "1 overdue securities have no due date agreed; excluded from max_days_overdue"
    ]


def test_status_from_status_engine_not_stored_column() -> None:
    """Persisted status says ACTIVE, but giving_date/due_date make the
    COMPUTED status OVERDUE — the tool must go by the computed status."""
    security = _active_security(due_date=date(2026, 3, 1), status=SecurityStatus.ACTIVE)
    tool = _build([security])

    overdue_result = tool.execute(_Args(status="overdue"))
    assert overdue_result["count"] == 1

    active_result = tool.execute(_Args(status="active"))
    assert active_result["count"] == 0


def test_projection_has_no_names_and_exact_keys() -> None:
    dated_overdue = _active_security(due_date=date(2026, 3, 1))
    undated_overdue = _active_security(due_date=None)
    tool = _build([dated_overdue, undated_overdue])

    with_notes = tool.execute(_Args(status="overdue"))
    assert set(with_notes.keys()) == {
        "ok", "status", "count", "total_amount", "overdue",
        "overdue_undated", "ref_ids", "max_days_overdue", "notes",
    }

    without_notes = tool.execute(_Args(status="active"))
    assert set(without_notes.keys()) == {
        "ok", "status", "count", "total_amount", "overdue",
        "overdue_undated", "ref_ids", "max_days_overdue",
    }

    for name_field in ("borrower_name", "borrower_group", "depositor_name", "depositor_group"):
        assert name_field not in with_notes
        assert name_field not in without_notes


def test_total_amount_is_decimal_string_via_security_ordering() -> None:
    securities = [_active_security(amount=10000), _active_security(amount=20000)]
    tool = _build(securities)
    result = tool.execute(_Args(status="active"))
    assert result["total_amount"] == "30000.00"


def test_paidoff_status_rejected() -> None:
    tool = _build([])
    result = tool.execute(_Args(status="paidoff"))
    assert result["ok"] is False
    assert result["error"]["code"] == "UNSUPPORTED_STATUS"
    assert result["error"]["next_action"]


def test_output_json_serialisable() -> None:
    security = _active_security(due_date=None)
    tool = _build([security])
    success = tool.execute(_Args(status="overdue"))
    failure = tool.execute(_Args(status="paidoff"))
    json.dumps(success)
    json.dumps(failure)


def test_normalize_parity_with_blind_index() -> None:
    """`_normalize` mirrors `finhive.db.blind_index.normalize` (strip +
    lowercase) exactly, without importing it (see module docstring)."""
    samples = [
        "Sharma Group", "  chennai circle  ", "MUMBAI", "b1", " b_1 ",
        # "Straße" kills a `.casefold()` mutant: casefold() maps 'ß' -> "ss"
        # ("strasse"), .lower() does not ("straße") -- only .lower() mirrors
        # blind_index.normalize.
        "Straße",
        # Tab-padded, not just space-padded: kills a `.strip(" ")`-only
        # mutant that a plain-looking `.strip()` reimplementation could
        # regress to.
        "\t\tSharma Group\t\t",
    ]
    for sample in samples:
        assert _normalize(sample) == blind_index.normalize(sample)


# ── F-004: filter by a named person, not only a group ──────────────────────


def test_borrower_name_filter_counts_only_that_borrower() -> None:
    """F-004: `Is deepak menon overdue?` had no name filter to use, so the
    model jammed the B-token into borrower_group and the turn failed."""
    securities = [
        _active_security(
            borrower_name="deepak menon", borrower_group="menon traders", due_date=None
        ),
        _active_security(borrower_name="anil menon", borrower_group="menon traders", due_date=None),
    ]
    tool = _build(securities)
    result = tool.execute(_Args(status="overdue", borrower_name="Deepak Menon"))
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["ref_ids"] == [str(securities[0].reference_id)]


def test_depositor_name_filter_counts_only_that_depositor() -> None:
    securities = [
        _active_security(depositor_name="arjun rao"),
        _active_security(depositor_name="meera iyer"),
    ]
    tool = _build(securities)
    result = tool.execute(_Args(status="active", depositor_name="arjun rao"))
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["ref_ids"] == [str(securities[0].reference_id)]


def test_unknown_borrower_name_returns_resolve_first_error_not_zero() -> None:
    securities = [_active_security(borrower_name="deepak menon")]
    tool = _build(securities)
    result = tool.execute(_Args(status="overdue", borrower_name="deepak"))
    assert result["ok"] is False
    assert result["error"]["code"] == "UNRESOLVED_ENTITY"
    assert result["error"]["field"] == "borrower_name"
    assert "count" not in result


def test_name_from_wrong_field_rejected() -> None:
    securities = [_active_security(borrower_name="deepak menon", depositor_name="arjun rao")]
    tool = _build(securities)
    result = tool.execute(_Args(status="active", depositor_name="deepak menon"))
    assert result["ok"] is False
    assert result["error"]["field"] == "depositor_name"


def test_query_securities_args_accept_name_filters() -> None:
    from loan_manager.application.agent.tools.args import QuerySecurities

    args = QuerySecurities.model_validate({"status": "overdue", "borrower_name": "deepak menon"})
    assert args.borrower_name == "deepak menon"
    args = QuerySecurities.model_validate({"status": "active", "depositor_name": "arjun rao"})
    assert args.depositor_name == "arjun rao"


def test_borrower_token_under_borrower_name_round_trips_to_a_count() -> None:
    """F-004 trace shape: the model names one person by their B-token. Under
    `borrower_name` it now detokenises, validates and filters; before the
    fix the only slot was `borrower_group`, where the B-token is rejected."""
    from loan_manager.application.agent.tokeniser import TokenKind, TokenMap
    from loan_manager.application.agent.tool_registry import parse_args
    from loan_manager.domain.services.entity_resolver import EntityResolver

    securities = [
        _active_security(
            borrower_name="deepak menon", borrower_group="menon traders", due_date=None
        ),
        _active_security(borrower_name="anil menon", borrower_group="menon traders", due_date=None),
    ]
    tm = TokenMap(EntityResolver({"borrower_name": ["deepak menon", "anil menon"]}))
    b_token = tm.token_for(TokenKind.BORROWER, "deepak menon")

    args = parse_args(
        "query_securities",
        tm.detokenise_args(f'{{"status": "overdue", "borrower_name": "{b_token}"}}'),
    )
    result = _build(securities).execute(args)

    assert result["ok"] is True
    assert result["count"] == 1
    assert result["overdue_undated"] == 1
