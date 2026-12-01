"""Wave 0 contract: which model answers, and the masking gate in front of every model.

Target path: src/Loan Manager/loan_manager/application/agent/llm_router.py
Built by: lane F. Used by: the agent graph (lane F), the Laya judge and tracing (lane G).

Owner decisions (2026-12-01, ARB D-19 draft):
- GPT models answer first until the home box serves. After that the local model
  answers first and GPT is the fallback. This reverses D-18 section 5.
- gpt-6-luna is the default. GPT-6.1 Sol is the step-up (its OpenRouter id is
  checked when lane F wires it; until then "openai/gpt-6-sol").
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
         "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-6-sol",
         "api_key_env": "OPENROUTER_API_KEY"}
      ]
    }
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional, Protocol

from loan_manager.application.agent.llm_port import Completion, LLMPort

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
    fallback_reason: Optional[str] = None  # an exception type name only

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
