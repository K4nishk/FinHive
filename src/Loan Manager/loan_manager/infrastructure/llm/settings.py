"""KCH-234: typed load of `data/settings.json["llm"]` (JSON, not TOML —
`config.py:SETTINGS_FILE` is the single settings file the rest of the app
already reads and writes)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from loan_manager.application.agent.llm_port import LLMConfigError
from loan_manager.application.agent.llm_router import (
    DEFAULT_DAILY_CALL_CAP,
    RESERVE_COMPLETION_TOKENS,
    RouteTier,
)
from loan_manager.config import SETTINGS_FILE


class LLMSettings(BaseModel):
    """`extra="ignore"` so `measured_usd_per_call`, `measured_on`,
    `measured_with` and `quirks` — human-facing provenance fields, not
    request parameters — pass through `settings.json` without needing a
    field here. `frozen=True`: a loaded settings object is a value, never
    mutated after `load_llm_settings()` returns it."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    base_url: HttpUrl
    model: str
    api_key_env: str
    # 0 is a legal temperature (ORCH: some providers coerce it, but rejecting
    # it here would be enforcing a provider quirk in a field that is not
    # provider-specific); data/settings.json ships 0.1.
    temperature: float = Field(default=0.1, ge=0, le=2)
    max_steps: int = Field(ge=1, le=20)
    timeout_s: float = Field(gt=0, le=300)
    # LLM06 (#85): the longest reply a call may return. It is sent in every request
    # AND is the reply size the router reserves against the monthly cap, so one
    # number bounds what a call can cost. A reply that hits it ends `length`.
    max_tokens: int = Field(default=RESERVE_COMPLETION_TOKENS, ge=1, le=32_000)


def load_llm_settings(path: Path = SETTINGS_FILE) -> LLMSettings:
    # A missing file or "llm" block (an MVP1 settings.json kept through a
    # local edit) is a configuration gap, so it raises LLMConfigError and the
    # tab shows its "not configured" text instead of a generic failure.
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LLMConfigError(f"settings file not found: {path}") from exc
    if "llm" not in data:
        raise LLMConfigError(f'no "llm" block in {path}; update it from the repo copy')
    return LLMSettings(**data["llm"])


# --- router settings (lane F, #74) ------------------------------------------
# `llm.allow_cloud`, `llm.monthly_cap_usd` and `llm.routes` sit beside the flat
# keys above. A settings file without `routes` gets the documented defaults, so
# an older data/settings.json keeps working.

DEFAULT_CAP_USD = Decimal("5")
OPENROUTER_URL = "https://openrouter.ai/api/v1"
PRIMARY_MODEL = "openai/gpt-6-luna"
# Checked against https://openrouter.ai/api/v1/models on 2026-12-01.
STEP_UP_MODEL = "openai/gpt-6.1-sol"


class RouteSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str
    tier: RouteTier
    model: str
    base_url: HttpUrl
    enabled: bool = True
    api_key_env: str | None = None
    timeout_s: float | None = Field(default=None, gt=0, le=300)


class RouterSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    allow_cloud: bool = True
    monthly_cap_usd: Decimal = Field(default=DEFAULT_CAP_USD, ge=0)
    # Q21: every request sent to a cloud model counts one. Resets at midnight IST.
    daily_call_cap: int = Field(default=DEFAULT_DAILY_CALL_CAP, ge=1)
    routes: tuple[RouteSettings, ...] = ()


DEFAULT_KEY_ENV = "OPENROUTER_API_KEY"


def cloud_key_env(router: RouterSettings) -> str | None:
    """The one environment variable that holds the key of every enabled cloud route; None when
    cloud is off or no cloud route is enabled (so no key is read and no spend file is opened).

    Both caps count per API key (Q38), so every enabled cloud route must use the SAME key: a
    route with a key of its own would be counted in another key's spend file. Mixed keys are a
    configuration error (`LLMConfigError`), raised before any client is built (review S2)."""
    if not router.allow_cloud:
        return None
    names = {
        route.api_key_env or DEFAULT_KEY_ENV
        for route in router.routes
        if route.enabled and route.tier is not RouteTier.LOCAL
    }
    if len(names) > 1:
        raise LLMConfigError(
            "every enabled cloud route must use the same api_key_env: the two spending caps "
            "count per API key"
        )
    return next(iter(names), None)


def default_routes() -> tuple[RouteSettings, ...]:
    return (
        RouteSettings(
            name="home-box", tier=RouteTier.LOCAL, model="local", enabled=False,
            base_url="http://127.0.0.1:8000/v1",
        ),
        RouteSettings(
            name="openrouter-luna", tier=RouteTier.PRIMARY, model=PRIMARY_MODEL,
            base_url=OPENROUTER_URL, api_key_env="OPENROUTER_API_KEY",
        ),
        RouteSettings(
            name="openrouter-sol", tier=RouteTier.STEP_UP, model=STEP_UP_MODEL,
            base_url=OPENROUTER_URL, api_key_env="OPENROUTER_API_KEY",
        ),
    )


def load_router_settings(path: Path = SETTINGS_FILE) -> RouterSettings:
    """The router block of `data/settings.json["llm"]`. A missing file or block
    is an `LLMConfigError`, as in `load_llm_settings`."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LLMConfigError(f"settings file not found: {path}") from exc
    if "llm" not in data:
        raise LLMConfigError(f'no "llm" block in {path}; update it from the repo copy')
    block = data["llm"]
    return RouterSettings(
        allow_cloud=block.get("allow_cloud", True),
        monthly_cap_usd=Decimal(str(block.get("monthly_cap_usd", DEFAULT_CAP_USD))),
        daily_call_cap=block.get("daily_call_cap", DEFAULT_DAILY_CALL_CAP),
        routes=tuple(block.get("routes") or default_routes()),
    )
