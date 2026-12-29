"""build_propose_registry: assembles the four PROPOSE tool handlers
(extend_security, extend_overdue_batch, create_security, update_security -- KCH-243)
into a `ToolRegistry` (`tool_registry.py`, KCH-235). READ tools are
`read_tools.build_read_registry`'s scope -- this registry never carries one.

Built fresh per agent turn: `user_request`/`turn_id` are turn-scoped
(`ProposalContext`), so a new registry -- not a cached one -- is the unit
that ties every report a turn's tool calls write back to that turn.
"""
from __future__ import annotations

from collections.abc import Callable

from finhive_app.application.agent.tool_registry import ToolRegistry
from finhive_app.application.agent.tools.propose_common import ProposalContext
from finhive_app.application.agent.tools.propose_create import CreateSecurityTool
from finhive_app.application.agent.tools.propose_extend import (
    ExtendOverdueBatchTool,
    ExtendSecurityTool,
)
from finhive_app.application.agent.tools.propose_update import UpdateSecurityTool
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.use_cases.reports.calculate_interest import (
    CalculateInterest,
)
from finhive_app.application.use_cases.reports.generate_report import GenerateReport
from finhive_app.application.use_cases.reports.get_reports import GetPendingReports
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


def build_propose_registry(
    uow_factory: Callable,
    clock: Clock,
    event_bus: EventBus,
    *,
    user_request: str,
    turn_id: str | None = None,
    question_tokenised: str | None = None,
) -> ToolRegistry:
    ctx = ProposalContext(user_request, turn_id, question_tokenised)

    get_all_securities = GetAllSecurities(uow_factory, clock=clock)
    get_autocomplete = GetAutocompleteValues(uow_factory)
    build_resolver = BuildEntityResolver(get_autocomplete)
    get_pending_reports = GetPendingReports(uow_factory)
    get_all_deposits = GetAllDeposits(uow_factory, clock=clock)
    deposit_autocomplete = GetDepositAutocompleteValues(uow_factory)
    calculate_interest = CalculateInterest(uow_factory)
    generate_report = GenerateReport(uow_factory, event_bus, clock)

    build_deposit_resolver = BuildEntityResolver(deposit_autocomplete)

    extend_tool = ExtendSecurityTool(
        get_all_securities, get_pending_reports, generate_report, clock, ctx, get_all_deposits
    )
    batch_tool = ExtendOverdueBatchTool(
        get_all_securities,
        get_autocomplete,
        build_resolver,
        get_pending_reports,
        calculate_interest,
        generate_report,
        clock,
        ctx,
        deposits=(
            get_all_deposits,
            deposit_autocomplete,
            build_deposit_resolver,
        ),
    )
    create_tool = CreateSecurityTool(
        get_autocomplete,
        build_resolver,
        generate_report,
        clock,
        ctx,
        deposits=(deposit_autocomplete, build_deposit_resolver),
    )
    update_tool = UpdateSecurityTool(
        get_all_securities,
        get_autocomplete,
        build_resolver,
        get_pending_reports,
        generate_report,
        ctx,
        deposits=(get_all_deposits, deposit_autocomplete, build_deposit_resolver),
    )

    return ToolRegistry(
        {
            "extend_security": extend_tool.execute,
            "extend_overdue_batch": batch_tool.execute,
            "create_security": create_tool.execute,
            "update_security": update_tool.execute,
        }
    )
