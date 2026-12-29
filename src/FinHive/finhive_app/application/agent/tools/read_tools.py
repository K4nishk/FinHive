"""build_read_registry: assembles the six READ tool handlers (KCH-237) into
a `ToolRegistry` (`tool_registry.py`, KCH-235). PROPOSE tools are KCH-243's
scope — this registry never carries one.
"""
from __future__ import annotations

from collections.abc import Callable

from finhive_app.application.agent.tool_registry import ToolRegistry
from finhive_app.application.agent.tools.read_context import GetCurrentContextTool
from finhive_app.application.agent.tools.read_format import FormatInrTool
from finhive_app.application.agent.tools.read_interest import CalculateInterestTool
from finhive_app.application.agent.tools.read_portfolio import GetPortfolioSummaryTool
from finhive_app.application.agent.tools.read_query_securities import QuerySecuritiesTool
from finhive_app.application.agent.tools.read_resolve import ResolveEntityTool
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.use_cases.securities.build_entity_resolver import (
    BuildEntityResolver,
)
from finhive_app.application.use_cases.securities.get_autocomplete import (
    GetAutocompleteValues,
    GetDepositAutocompleteValues,
)
from finhive_app.application.use_cases.securities.get_securities import (
    GetAllDeposits,
    GetAllSecurities,
)


def build_read_registry(uow_factory: Callable, clock: Clock) -> ToolRegistry:
    get_all_securities = GetAllSecurities(uow_factory, clock=clock)
    get_autocomplete = GetAutocompleteValues(uow_factory)
    build_resolver = BuildEntityResolver(get_autocomplete)
    get_all_deposits = GetAllDeposits(uow_factory, clock=clock)
    deposit_autocomplete = GetDepositAutocompleteValues(uow_factory)

    return ToolRegistry(
        {
            "get_current_context": GetCurrentContextTool(clock).execute,
            "resolve_entity": ResolveEntityTool(
                build_resolver, BuildEntityResolver(deposit_autocomplete)
            ).execute,
            "query_securities": QuerySecuritiesTool(
                get_all_securities,
                get_autocomplete,
                clock,
                deposits=(get_all_deposits, deposit_autocomplete),
            ).execute,
            "get_portfolio_summary": GetPortfolioSummaryTool(
                get_all_securities, clock, get_all_deposits
            ).execute,
            "calculate_interest": CalculateInterestTool(
                get_all_securities, get_all_deposits
            ).execute,
            "format_inr": FormatInrTool().execute,
        }
    )
