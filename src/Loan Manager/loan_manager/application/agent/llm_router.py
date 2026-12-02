"""Wave 0 contract: which model answers, and the masking gate in front of every model.

Target path: src/Loan Manager/loan_manager/application/agent/llm_router.py
Built by: lane F. Used by: the agent graph (lane F), the Laya judge and tracing (lane G).

Owner decisions (2026-12-01, ARB D-19 draft):
- GPT models answer first until the home box serves. After that the local model
  answers first and GPT is the fallback. This reverses D-18 section 5.
- gpt-6-luna is the default. GPT-6.1 Sol is the step-up (its OpenRouter id is
  checked on 2026-12-01 against openrouter.ai/api/v1/models: "openai/gpt-6.1-sol").
- All cloud calls go through OpenRouter (ARB D-4a).
- Names and amounts are masked before ANY model sees them, local models included.

Routing rules the implementation must keep:
1. `MaskingGate.check` runs before every route, local included. A failed check
   raises `MaskingViolation`, sends nothing, and never falls back.
2. Fallback happens only on LLMTimeoutError, LLMUnavailableError or LLMResponseError,
   in route order. `fallback_reason` holds the exception type name, never its text.
3. `step_up=True` starts at the STEP_UP route. The graph asks for it after a failed
   argument validation, or when the step count passes STEP_UP_AFTER_STEPS.
4. Setting `llm.allow_cloud = false` removes every cloud route. The tab then says
   the assistant is unavailable instead of falling back.
5. Every answer that a cloud route produced is labelled in the trace and in the UI.

Settings block (data/settings.json):

    "llm": {
      "allow_cloud": true,
      "routes": [
        {"name": "home-box", "tier": "local", "enabled": false,
         "base_url": "http://<box>:8000/v1", "model": "<E2 spike winner>"},
        {"name": "openrouter-luna", "tier": "primary",
         "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-6-luna",
         "api_key_env": "OPENROUTER_API_KEY"},
        {"name": "openrouter-sol", "tier": "step_up",
         "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-6.1-sol",
         "api_key_env": "OPENROUTER_API_KEY"}
      ]
    }
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import Enum
from typing import Any, Protocol

from loan_manager.application.agent.grounding import raw_money_leak
from loan_manager.application.agent.llm_port import (
    Completion,
    LLMError,
    LLMPort,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from loan_manager.application.agent.tokeniser import (
    PlaintextLeakError,
    TokenBudgetExceededError,
    TokenMap,
    assert_no_plaintext,
)

STEP_UP_AFTER_STEPS = 4


class RouteTier(str, Enum):
    LOCAL = "local"  # the home box (vLLM); first once it serves
    PRIMARY = "primary"  # gpt-6-luna via OpenRouter
    STEP_UP = "step_up"  # GPT-6.1 Sol via OpenRouter


@dataclass(frozen=True)
class ModelRoute:
    name: str
    tier: RouteTier
    model: str
    port: LLMPort


@dataclass(frozen=True)
class RoutedCompletion:
    completion: Completion
    route: str  # the ModelRoute.name that answered
    tier: RouteTier
    fell_back: bool  # True when an earlier route failed first
    fallback_reason: str | None = None  # an exception type name only

    @property
    def from_cloud(self) -> bool:
        return self.tier is not RouteTier.LOCAL


class MaskingViolation(Exception):
    """A message about to leave the process still holds a raw amount or a
    protected name. Nothing was sent. The turn ends as BLOCKED_PLAINTEXT."""


class MaskingGate(Protocol):
    """Built on the existing checks: grounding.raw_money_leak and the
    protected-name index (GetProtectedNames / EntityIndex)."""

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None: ...


class LLMRouter(Protocol):
    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
        *,
        step_up: bool = False,
    ) -> RoutedCompletion: ...


# ---------------------------------------------------------------------------
# Implementation (lane F, issue #74)
# ---------------------------------------------------------------------------
logger = logging.getLogger(__name__)

# The only failures that move a request to the next route. Anything else
# (a config error, a masking failure, a bug) ends the call.
FALLBACK_ERRORS: tuple[type[LLMError], ...] = (
    LLMTimeoutError,
    LLMUnavailableError,
    LLMResponseError,
)
DEFAULT_MONTHLY_CAP_USD = Decimal("5")
CAP_WARN_FRACTION = Decimal("0.8")
# Marks a cost the router filled in because the provider reported none.
ASSUMED_PRICE_VERSION = "assumed-dearest-route"
_OPAQUE_ID_KEYS = frozenset({"id", "tool_call_id", "call_id"})


class NoRouteError(LLMError):
    """No route is left to try (cloud switched off, or every route disabled).
    Never a reason to fall back: there is nothing to fall back to."""


class CloudDisabledError(NoRouteError):
    """`llm.allow_cloud` is false and no local route can answer."""


class SpendCapReachedError(NoRouteError):
    """Month-to-date cloud spend has reached `llm.monthly_cap_usd`. No cloud
    call is made."""


class SpendMeter(Protocol):
    """Month-to-date cloud spend, read from the recorded turns (Usage.cost_usd)."""

    def month_to_date_usd(self) -> Decimal: ...


class NoSpendMeter:
    def month_to_date_usd(self) -> Decimal:
        return Decimal(0)


@dataclass(frozen=True)
class SpendStatus:
    spent_usd: Decimal
    cap_usd: Decimal

    @property
    def fraction(self) -> Decimal:
        if self.cap_usd <= 0:
            return Decimal(1)
        return self.spent_usd / self.cap_usd

    @property
    def warn(self) -> bool:
        return CAP_WARN_FRACTION <= self.fraction < 1

    @property
    def reached(self) -> bool:
        return self.fraction >= 1


def _string_leaves(node: Any, key: str | None = None) -> Iterable[str]:
    if isinstance(node, Mapping):
        for k, v in node.items():
            yield from _string_leaves(v, str(k))
    elif isinstance(node, (list, tuple)):
        for v in node:
            yield from _string_leaves(v, key)
    elif isinstance(node, str) and key not in _OPAQUE_ID_KEYS:
        yield node


class RawMoneyGate:
    """Refuses any string leaf that renders a raw money amount. Needs no
    conversation, so it is the gate of last resort for a router with none."""

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None:
        for leaf in _string_leaves(list(messages)):
            if raw_money_leak(leaf):
                raise MaskingViolation("a raw amount is in the outbound messages")


class TokenMapGate:
    """The full per-conversation check: the protected-name index and every issued
    token's text (`assert_no_plaintext`) plus the raw-money scan."""

    def __init__(self, token_map: TokenMap) -> None:
        self._token_map = token_map
        self._money = RawMoneyGate()

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None:
        self._money.check(messages)
        try:
            assert_no_plaintext({"messages": list(messages)}, self._token_map)
        except TokenBudgetExceededError:
            raise
        except PlaintextLeakError as exc:
            raise MaskingViolation("a name or amount is in the outbound messages") from exc


def _ordered(routes: Sequence[ModelRoute], step_up: bool) -> list[ModelRoute]:
    if not step_up:
        return list(routes)
    first = [r for r in routes if r.tier is RouteTier.STEP_UP]
    return first + [r for r in routes if r.tier is not RouteTier.STEP_UP]


class RoutingLLM:
    """The implementation of `LLMRouter`. Route order is the settings order.

    `with_gate` returns a per-turn view that shares the routes and the meter but
    owns its gate and its in-turn spend, so one conversation's token map never
    checks another's messages."""

    def __init__(
        self,
        routes: Sequence[ModelRoute],
        *,
        gate: MaskingGate | None = None,
        allow_cloud: bool = True,
        cap_usd: Decimal = DEFAULT_MONTHLY_CAP_USD,
        meter: SpendMeter | None = None,
        unknown_cost: Callable[[Completion], Decimal | None] | None = None,
    ) -> None:
        self._all_routes = tuple(routes)
        self._gate: MaskingGate = gate or RawMoneyGate()
        self._allow_cloud = allow_cloud
        self._cap = Decimal(cap_usd)
        self._meter: SpendMeter = meter or NoSpendMeter()
        self._unknown_cost = unknown_cost
        self._turn_spend = Decimal(0)

    @classmethod
    def single(cls, port: LLMPort, name: str = "default") -> RoutingLLM:
        """One cloud-tier route over `port` (tests, and callers with no settings)."""
        return cls([ModelRoute(name, RouteTier.PRIMARY, name, port)])

    def with_gate(self, gate: MaskingGate) -> RoutingLLM:
        return RoutingLLM(
            self._all_routes,
            gate=gate,
            allow_cloud=self._allow_cloud,
            cap_usd=self._cap,
            meter=self._meter,
            unknown_cost=self._unknown_cost,
        )

    @property
    def has_meter(self) -> bool:
        return not isinstance(self._meter, NoSpendMeter)

    def recorded_spend_status(self) -> SpendStatus:
        """Month-to-date from the recorded turns alone. Read it after the turn
        is recorded: adding this turn's own spend as well would count it twice."""
        return SpendStatus(self._meter.month_to_date_usd(), self._cap)

    def spend_status(self) -> SpendStatus:
        return SpendStatus(self._meter.month_to_date_usd() + self._turn_spend, self._cap)

    def _usable(self, step_up: bool) -> list[ModelRoute]:
        routes = _ordered(self._all_routes, step_up)
        if not self._allow_cloud:
            routes = [r for r in routes if r.tier is RouteTier.LOCAL]
            if not routes:
                raise CloudDisabledError("llm.allow_cloud is off and no local route is enabled")
        elif self.spend_status().reached:
            routes = [r for r in routes if r.tier is RouteTier.LOCAL]
            if not routes:
                raise SpendCapReachedError("the monthly cloud spending cap is reached")
        if not routes:
            raise NoRouteError("no model route is enabled")
        return routes

    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
        *,
        step_up: bool = False,
    ) -> RoutedCompletion:
        routes = self._usable(step_up)
        failure: LLMError | None = None
        for route in routes:
            if route.tier is not RouteTier.LOCAL and self.spend_status().reached:
                break  # the cap was crossed by an earlier attempt this call
            # Before every route, the local one included. A violation leaves
            # the process with nothing sent and is never a reason to fall back.
            self._gate.check(messages)
            try:
                completion = route.port.complete(messages, tools)
            except FALLBACK_ERRORS as exc:
                failure = exc
                logger.warning("model route %s failed: %s", route.name, type(exc).__name__)
                continue
            completion = self._priced(route, completion)
            cost = completion.usage.cost_usd
            if cost is not None and route.tier is not RouteTier.LOCAL:
                self._turn_spend += cost
            return RoutedCompletion(
                completion=completion,
                route=route.name,
                tier=route.tier,
                fell_back=failure is not None,
                fallback_reason=type(failure).__name__ if failure is not None else None,
            )
        if failure is not None:
            raise failure
        raise SpendCapReachedError("the monthly cloud spending cap is reached")

    def _priced(self, route: ModelRoute, completion: Completion) -> Completion:
        """Fill an unreported cost so the recorded turn and the cap never see
        "unknown" as free. A local call costs 0. An unpriced cloud call is
        counted at the dearest known route (LLM06: fail towards spending less)."""
        usage = completion.usage
        if usage.cost_usd is not None:
            return completion
        if route.tier is RouteTier.LOCAL:
            return replace(completion, usage=replace(usage, cost_usd=Decimal(0)))
        estimate = self._unknown_cost(completion) if self._unknown_cost else None
        if estimate is None:
            return completion
        return replace(
            completion,
            usage=replace(usage, cost_usd=estimate, price_version=ASSUMED_PRICE_VERSION),
        )
