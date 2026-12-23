"""The two lists a read tool covers (Q220). Their figures are never added together (Q225):
with no list named, each list's result comes back under its own key."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from finhive_app.application.agent.tools.observations import ok

Reader = TypeVar("Reader")


def per_list(
    chosen: str | None,
    securities: Reader,
    deposits: Reader | None,
    run: Callable[[Reader], dict[str, Any]],
) -> dict[str, Any]:
    """`deposits` is None only where a caller wired no Deposits reader: securities alone."""
    if chosen == "deposits" and deposits is not None:
        return {**run(deposits), "list": "deposits"}
    if chosen is not None or deposits is None:
        return run(securities)
    results = {"securities": run(securities), "deposits": run(deposits)}
    if not any(result["ok"] for result in results.values()):
        return results["securities"]
    return ok(**results)
