"""Builds the `LLMRouter` from `data/settings.json` (lane F, #74; ARB D-18).

Route order is the settings order. A disabled route is never built. With
`llm.allow_cloud` false no cloud client is built at all, so no key is needed and
no cloud call is possible.
"""
from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from loan_manager.application.agent.llm_port import LLMConfigError, LLMPort
from loan_manager.application.agent.llm_router import (
    CostEstimator,
    ModelRoute,
    RouteTier,
    RoutingLLM,
    SpendLedger,
    SpendMeter,
    UnpricedModelError,
)
from loan_manager.infrastructure.llm import pricing
from loan_manager.infrastructure.llm.settings import (
    LLMSettings,
    RouterSettings,
    RouteSettings,
    cloud_key_env,
)


class PriceTableEstimator:
    """The configured price per token: `prices.json`, read through `pricing`.
    A model that is not in the table has no price (`None`), so it cannot be
    routed to (#85)."""

    def __init__(self, path: Path = pricing.PRICES_FILE) -> None:
        self._path = path

    def estimate(self, model: str, prompt_tokens: int, completion_tokens: int) -> Decimal | None:
        return pricing.cost_for(model, prompt_tokens, completion_tokens, self._path)[0]


# A local route needs no key; the client still wants a name for one.
_LOCAL_KEY = "local-no-key"


def _hosted_timeout(timeout_s: float) -> float:
    """In hosted mode a model call ends before the request's own time limit (C2 review S2): the
    504 cannot stop a worker thread, so the call itself must not outlast it."""
    from loan_manager import config

    cap = config.model_call_timeout_cap_seconds()
    return timeout_s if cap is None else min(timeout_s, cap)


def _port(
    route: RouteSettings, base: LLMSettings, client_factory: Callable[..., LLMPort]
) -> LLMPort:
    settings = LLMSettings(
        base_url=route.base_url,
        model=route.model,
        api_key_env=route.api_key_env or "UNUSED_LOCAL_ROUTE",
        temperature=base.temperature,
        max_steps=base.max_steps,
        timeout_s=_hosted_timeout(route.timeout_s or base.timeout_s),
        max_tokens=base.max_tokens,
    )
    if route.tier is RouteTier.LOCAL:
        return client_factory(settings, api_key=_LOCAL_KEY)
    if not route.api_key_env:
        raise LLMConfigError(f"route {route.name!r} has no api_key_env")
    return client_factory(settings)


def build_router(
    router: RouterSettings,
    base: LLMSettings,
    meter: SpendMeter | SpendLedger,
    *,
    client_factory: Callable[..., Any] | None = None,
    cost_estimator: CostEstimator | None = None,
    on_cap_hit: Callable[[str], None] | None = None,
    wrap_client: Callable[[LLMPort], LLMPort] | None = None,
) -> RoutingLLM:
    """Build the router. Every cloud route needs a configured price: a model
    that is not in the price table fails the build, before any client is made. A
    spend meter is required, so no router can bypass the monthly cap. `wrap_client` (an eval's
    recorder) wraps each route's client INSIDE the router, so what it sees is one request and
    one completion, and the caps still come first."""
    cloud_key_env(router)  # mixed keys would be counted in the wrong spend file: refuse first
    estimator = cost_estimator or PriceTableEstimator()
    if client_factory is None:
        from loan_manager.infrastructure.llm.openai_compat_client import OpenAICompatClient

        client_factory = OpenAICompatClient
    routes: list[ModelRoute] = []
    for route in router.routes:
        if not route.enabled:
            continue
        if route.tier is not RouteTier.LOCAL and not router.allow_cloud:
            continue  # cloud is off: no client, no key, no call
        if route.tier is not RouteTier.LOCAL and estimator.estimate(route.model, 0, 0) is None:
            raise UnpricedModelError(f"model {route.model!r} has no configured price")
        port = _port(route, base, client_factory)
        if wrap_client is not None:
            port = wrap_client(port)
        routes.append(ModelRoute(route.name, route.tier, route.model, port))
    return RoutingLLM(
        routes,
        allow_cloud=router.allow_cloud,
        cap_usd=router.monthly_cap_usd,
        daily_call_cap=router.daily_call_cap,
        meter=meter,
        on_cap_hit=on_cap_hit,
        cost_estimator=estimator,
        reserve_completion_tokens=base.max_tokens,  # the same number every request sends
    )
