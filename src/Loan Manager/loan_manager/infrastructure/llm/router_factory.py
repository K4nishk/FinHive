"""Builds the `LLMRouter` from `data/settings.json` (lane F, #74; ARB D-18).

Route order is the settings order. A disabled route is never built. With
`llm.allow_cloud` false no cloud client is built at all, so no key is needed and
no cloud call is possible.
"""
from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from loan_manager.application.agent.llm_port import Completion, LLMConfigError, LLMPort
from loan_manager.application.agent.llm_router import (
    ModelRoute,
    RouteTier,
    RoutingLLM,
    SpendMeter,
)
from loan_manager.infrastructure.llm import pricing
from loan_manager.infrastructure.llm.settings import (
    STEP_UP_MODEL,
    LLMSettings,
    RouterSettings,
    RouteSettings,
)

# A cloud call whose cost the provider did not report is counted at the
# step-up model's price (the dearest known route). When the response carried no
# token counts either, these assumed sizes stand in; they are a guard, not a
# measurement.
ASSUMED_PROMPT_TOKENS = 8000
ASSUMED_COMPLETION_TOKENS = 1000


def dearest_route_cost(completion: Completion) -> Decimal | None:
    usage = completion.usage
    prompt = usage.prompt_tokens if usage.prompt_tokens is not None else ASSUMED_PROMPT_TOKENS
    out = (
        usage.completion_tokens
        if usage.completion_tokens is not None
        else ASSUMED_COMPLETION_TOKENS
    )
    return pricing.cost_for(STEP_UP_MODEL, prompt, out)[0]


# A local route needs no key; the client still wants a name for one.
_LOCAL_KEY = "local-no-key"


def _port(
    route: RouteSettings, base: LLMSettings, client_factory: Callable[..., LLMPort]
) -> LLMPort:
    settings = LLMSettings(
        base_url=route.base_url,
        model=route.model,
        api_key_env=route.api_key_env or "UNUSED_LOCAL_ROUTE",
        temperature=base.temperature,
        max_steps=base.max_steps,
        timeout_s=route.timeout_s or base.timeout_s,
    )
    if route.tier is RouteTier.LOCAL:
        return client_factory(settings, api_key=_LOCAL_KEY)
    if not route.api_key_env:
        raise LLMConfigError(f"route {route.name!r} has no api_key_env")
    return client_factory(settings)


def build_router(
    router: RouterSettings,
    base: LLMSettings,
    meter: SpendMeter | None = None,
    *,
    client_factory: Callable[..., Any] | None = None,
) -> RoutingLLM:
    if client_factory is None:
        from loan_manager.infrastructure.llm.openai_compat_client import OpenAICompatClient

        client_factory = OpenAICompatClient
    routes: list[ModelRoute] = []
    for route in router.routes:
        if not route.enabled:
            continue
        if route.tier is not RouteTier.LOCAL and not router.allow_cloud:
            continue  # cloud is off: no client, no key, no call
        port = _port(route, base, client_factory)
        routes.append(ModelRoute(route.name, route.tier, route.model, port))
    return RoutingLLM(
        routes,
        allow_cloud=router.allow_cloud,
        cap_usd=router.monthly_cap_usd,
        meter=meter,
        unknown_cost=dearest_route_cost,
    )
