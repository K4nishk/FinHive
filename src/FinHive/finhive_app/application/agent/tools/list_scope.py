"""The two lists a read tool covers (Q220). Their figures are never added together (Q225):
with no list named, each list's result comes back under its own key. The keys are singular: the
egress guard would refuse the request if a borrower's name held "securities" and a key did."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from finhive_app.application.agent.tools.observations import ok

Reader = TypeVar("Reader")


def _without_empty_totals(result: dict[str, Any]) -> dict[str, Any]:
    """A list with nothing in it has a count of 0 and no total: the egress guard would take
    a 0.00 total for a secret figure and refuse every later 0 in the request."""
    if 0 not in (result.get("count"), result.get("borrower_count")):
        return result
    return {k: v for k, v in result.items() if k not in ("total_amount", "total_exposure")}


def per_list(
    chosen: str | None,
    securities: Reader,
    deposits: Reader | None,
    run: Callable[[Reader], dict[str, Any]],
) -> dict[str, Any]:
    """`deposits` is None only where a caller wired no Deposits reader: securities alone."""
    if chosen == "deposit_list" and deposits is not None:
        return run(deposits)
    if chosen is not None or deposits is None:
        return run(securities)
    results = {
        "security_list": _without_empty_totals(run(securities)),
        "deposit_list": _without_empty_totals(run(deposits)),
    }
    if not any(result["ok"] for result in results.values()):
        return results["security_list"]
    return ok(**results)
