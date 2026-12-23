"""build_read_registry: assembles the six READ tool handlers (KCH-237) into
a `ToolRegistry` (`tool_registry.py`, KCH-235). PROPOSE tools are KCH-243's
scope — this registry never carries one.
"""
from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.agent.tool_registry import ToolRegistry
from loan_manager.application.agent.tools.read_context import GetCurrentContextTool
from loan_manager.application.agent.tools.read_format import FormatInrTool
from loan_manager.application.agent.tools.read_interest import CalculateInterestTool
from loan_manager.application.agent.tools.read_portfolio import GetPortfolioSummaryTool
from loan_manager.application.agent.tools.read_query_securities import QuerySecuritiesTool
from loan_manager.application.agent.tools.read_resolve import ResolveEntityTool
from loan_manager.application.interfaces.clock import Clock
from loan_manager.application.use_cases.securities.build_entity_resolver import (
    BuildEntityResolver,
)
from loan_manager.application.use_cases.securities.get_autocomplete import (
    GetAutocompleteValues,
)
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities


def build_read_registry(uow_factory: Callable, clock: Clock) -> ToolRegistry:
    get_all_securities = GetAllSecurities(uow_factory, clock=clock)
    get_autocomplete = GetAutocompleteValues(uow_factory)
    build_resolver = BuildEntityResolver(get_autocomplete)

    return ToolRegistry(
        {
            "get_current_context": GetCurrentContextTool(clock).execute,
            "resolve_entity": ResolveEntityTool(build_resolver).execute,
            "query_securities": QuerySecuritiesTool(
                get_all_securities, get_autocomplete, clock
            ).execute,
            "get_portfolio_summary": GetPortfolioSummaryTool(get_all_securities, clock).execute,
            "calculate_interest": CalculateInterestTool(get_all_securities).execute,
            "format_inr": FormatInrTool().execute,
        }
    )
