"""Q220/Q225: the read tools cover both lists and never add them together."""
from __future__ import annotations

from datetime import date

from finhive_app.application.agent.tool_registry import parse_args
from finhive_app.application.agent.tools.read_tools import build_read_registry
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.domain.value_objects.reference_id import DEPOSIT_REFERENCE_PREFIX
from finhive_app.domain.value_objects.status import SecurityStatus

from .conftest import make_security, uow_factory_for


def _registry(securities, deposits):
    base = uow_factory_for(securities)
    other = uow_factory_for(deposits)

    def factory():
        uow = base()
        uow.deposits = other().securities
        return uow

    return build_read_registry(factory, FixedClock(date(2026, 6, 1)))


def _entry(amount: int, prefix: str = ""):
    return make_security(
        reference_prefix=prefix,
        amount=amount,
        status=SecurityStatus.ACTIVE,
        giving_date=date(2026, 1, 1),
        due_date=date(2026, 12, 31),
    )


def _call(registry, name, args):
    return registry.handler(name)(parse_args(name, args))


def test_no_list_gives_both_lists_apart() -> None:
    registry = _registry([_entry(1000)], [_entry(500), _entry(700)])
    result = _call(registry, "query_securities", {"status": "active"})
    assert result["security_list"]["total_amount"] == "1000.00"
    assert result["deposit_list"]["total_amount"] == "1200.00"
    assert "total_amount" not in result and "count" not in result
    summary = _call(registry, "get_portfolio_summary", {})
    assert summary["security_list"]["total_exposure"] == "1000.00"
    assert summary["deposit_list"]["total_exposure"] == "1200.00"


def test_a_named_list_is_read_alone() -> None:
    registry = _registry([_entry(1000)], [_entry(500)])
    result = _call(registry, "query_securities", {"status": "active", "list": "deposit_list"})
    assert result["total_amount"] == "500.00"


def test_interest_uses_the_maths_of_the_list_it_reads() -> None:
    security, deposit = _entry(1000), _entry(1001, DEPOSIT_REFERENCE_PREFIX)
    registry = _registry([security], [deposit])
    args = {"rate": 10, "months": 1}
    lent = _call(registry, "calculate_interest", {"ref_id": str(security.reference_id), **args})
    held = _call(
        registry,
        "calculate_interest",
        {"ref_id": str(deposit.reference_id), "list": "deposit_list", **args},
    )
    assert str(lent.get("security_list", lent)["interest"]) == "8.33"
    assert str(held["interest"]) == "8.00"
