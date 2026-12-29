"""Unit tests for finhive_app.application.agent.tools.read_tools (KCH-237)."""
from __future__ import annotations

from datetime import date

import pytest
from finhive_app.application.agent.tool_registry import (
    TOOL_SPECS,
    ToolMode,
    UnknownToolError,
    parse_args,
)
from finhive_app.application.agent.tools.read_tools import build_read_registry
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.domain.value_objects.status import SecurityStatus

from .conftest import make_security, uow_factory_for

_READ_NAMES = {name for name, spec in TOOL_SPECS.items() if spec.mode is ToolMode.READ}
_PROPOSE_NAMES = {name for name, spec in TOOL_SPECS.items() if spec.mode is ToolMode.PROPOSE}


def test_registry_covers_exactly_read_specs() -> None:
    registry = build_read_registry(uow_factory_for([]), FixedClock(date(2026, 6, 1)))
    for name in _READ_NAMES:
        assert callable(registry.handler(name))
    for name in _PROPOSE_NAMES:
        with pytest.raises(UnknownToolError):
            registry.handler(name)


def test_handlers_dispatch_parsed_args() -> None:
    security = make_security(
        status=SecurityStatus.ACTIVE, giving_date=date(2026, 1, 1), due_date=date(2026, 12, 31)
    )
    registry = build_read_registry(uow_factory_for([security]), FixedClock(date(2026, 6, 1)))

    context_args = parse_args("get_current_context", {})
    context_result = registry.handler("get_current_context")(context_args)
    assert context_result["ok"] is True
    assert context_result["today"] == "2026-06-01"

    query_args = parse_args("query_securities", {"status": "active"})
    query_result = registry.handler("query_securities")(query_args)
    assert query_result["ok"] is True
    assert query_result["security_list"]["count"] == 1

    format_args = parse_args("format_inr", {"amount": "1500"})
    format_result = registry.handler("format_inr")(format_args)
    assert format_result == {"ok": True, "formatted": "₹1,500.00"}
