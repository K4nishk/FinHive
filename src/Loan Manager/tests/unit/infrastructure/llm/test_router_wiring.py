"""#74 the router's settings, factory and spend meter. No network: the client
factory is replaced by a recorder, and the meter reads an in-memory SQLite."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from loan_manager.application.agent.llm_port import Completion, LLMConfigError, Usage
from loan_manager.application.agent.llm_router import NoSpendMeter, RouteTier, UnpricedModelError
from loan_manager.config import SETTINGS_FILE
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.llm import pricing
from loan_manager.infrastructure.llm.router_factory import PriceTableEstimator, build_router
from loan_manager.infrastructure.llm.settings import (
    PRIMARY_MODEL,
    STEP_UP_MODEL,
    LLMSettings,
    RouterSettings,
    default_routes,
    load_llm_settings,
    load_router_settings,
)
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BASE = LLMSettings(
    base_url="https://openrouter.ai/api/v1", model="m", api_key_env="K",
    temperature=0.1, max_steps=6, timeout_s=60,
)


class Recorder:
    """Stands in for OpenAICompatClient: records how each route's client was built."""

    def __init__(self) -> None:
        self.built: list[tuple[str, str | None]] = []

    def __call__(self, settings, api_key=None):
        self.built.append((settings.model, api_key))
        return object()


def _write(tmp_path: Path, llm: dict) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"llm": llm}))
    return path


# ── settings ───────────────────────────────────────────────────────────────


def test_the_repo_settings_file_ships_the_documented_routes_and_a_five_dollar_cap() -> None:
    router = load_router_settings(SETTINGS_FILE)

    assert router.allow_cloud is True
    assert router.monthly_cap_usd == Decimal("5")
    assert [(r.name, r.tier, r.enabled, r.model) for r in router.routes] == [
        ("home-box", RouteTier.LOCAL, False, "local"),
        ("openrouter-luna", RouteTier.PRIMARY, True, "openai/gpt-6-luna"),
        ("openrouter-sol", RouteTier.STEP_UP, True, "openai/gpt-6.1-sol"),
    ]
    assert load_llm_settings(SETTINGS_FILE).max_steps == 6  # the flat keys still load


def test_model_ids_are_pinned() -> None:
    assert PRIMARY_MODEL == "openai/gpt-6-luna"
    assert STEP_UP_MODEL == "openai/gpt-6.1-sol"


def test_a_settings_file_without_routes_gets_the_defaults(tmp_path: Path) -> None:
    flat = {"base_url": "https://openrouter.ai/api/v1", "model": "m", "api_key_env": "K",
            "max_steps": 6, "timeout_s": 60}

    router = load_router_settings(_write(tmp_path, flat))

    assert router.allow_cloud is True and router.monthly_cap_usd == Decimal("5")
    assert router.routes == default_routes()
    assert [r.enabled for r in router.routes] == [False, True, True]


def test_allow_cloud_and_cap_come_from_the_file(tmp_path: Path) -> None:
    router = load_router_settings(
        _write(tmp_path, {"allow_cloud": False, "monthly_cap_usd": "7.50"})
    )

    assert router.allow_cloud is False and router.monthly_cap_usd == Decimal("7.50")


def test_a_missing_llm_block_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    path.write_text("{}")

    with pytest.raises(LLMConfigError):
        load_router_settings(path)
    with pytest.raises(LLMConfigError):
        load_router_settings(tmp_path / "absent.json")


# ── factory ────────────────────────────────────────────────────────────────


def test_the_factory_builds_enabled_routes_in_settings_order_and_skips_the_home_box() -> None:
    recorder = Recorder()

    router = build_router(
        RouterSettings(routes=default_routes()), BASE, NoSpendMeter(), client_factory=recorder
    )

    assert [(r.name, r.tier) for r in router._all_routes] == [
        ("openrouter-luna", RouteTier.PRIMARY), ("openrouter-sol", RouteTier.STEP_UP),
    ]
    assert recorder.built == [(PRIMARY_MODEL, None), (STEP_UP_MODEL, None)]


def test_allow_cloud_off_builds_no_cloud_client_and_needs_no_key() -> None:
    recorder = Recorder()

    router = build_router(
        RouterSettings(allow_cloud=False, routes=default_routes()), BASE, NoSpendMeter(),
        client_factory=recorder,
    )

    assert router._all_routes == () and recorder.built == []


def test_an_enabled_local_route_is_built_without_a_key() -> None:
    recorder = Recorder()
    routes = tuple(r.model_copy(update={"enabled": True}) if r.tier is RouteTier.LOCAL else r
                   for r in default_routes())

    build_router(
        RouterSettings(allow_cloud=False, routes=routes), BASE, NoSpendMeter(),
        client_factory=recorder,
    )

    assert recorder.built == [("local", "local-no-key")]


def test_a_cloud_route_without_a_key_name_is_a_config_error() -> None:
    routes = tuple(r.model_copy(update={"api_key_env": None}) if r.tier is RouteTier.PRIMARY else r
                   for r in default_routes())

    with pytest.raises(LLMConfigError):
        build_router(RouterSettings(routes=routes), BASE, NoSpendMeter(), client_factory=Recorder())


# ── prices ─────────────────────────────────────────────────────────────────


def test_the_two_gpt_models_have_evidenced_prices() -> None:
    luna, _ = pricing.cost_for(PRIMARY_MODEL, 1_000_000, 1_000_000)
    sol, version = pricing.cost_for(STEP_UP_MODEL, 1_000_000, 1_000_000)

    assert luna == Decimal("0.600000")  # 0.10 + 0.50 per Mtok, OpenRouter list 2026-12-01
    assert sol == Decimal("12.000000") and version


# ── spend meter ────────────────────────────────────────────────────────────

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def factory():

    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def test_an_empty_month_is_zero(factory) -> None:
    assert SqlAlchemySpendMeter(factory, now=lambda: NOW).month_to_date_usd() == Decimal(0)


# ── #85: every cloud route is priced, or the router is not built ────────────


def test_the_price_table_prices_the_known_tokens_at_each_models_own_rate() -> None:
    estimator = PriceTableEstimator()

    assert estimator.estimate(STEP_UP_MODEL, 1_000_000, 1_000_000) == Decimal("12.000000")
    assert estimator.estimate(PRIMARY_MODEL, 1_000_000, 1_000_000) == Decimal("0.600000")


def test_a_model_not_in_the_price_table_has_no_price() -> None:
    assert PriceTableEstimator().estimate("vendor/unlisted", 1000, 100) is None


def test_a_cloud_route_with_no_configured_price_fails_the_build_before_any_client_is_made() -> None:
    recorder = Recorder()
    routes = tuple(r.model_copy(update={"model": "vendor/unlisted"}) if r.tier is RouteTier.PRIMARY
                   else r for r in default_routes())

    with pytest.raises(UnpricedModelError):
        build_router(RouterSettings(routes=routes), BASE, NoSpendMeter(), client_factory=recorder)

    assert recorder.built == []


def test_a_disabled_or_local_route_needs_no_price() -> None:
    routes = tuple(
        r.model_copy(update={"model": "vendor/unlisted"}) if r.tier is RouteTier.LOCAL
        else r.model_copy(update={"enabled": False, "model": "vendor/unlisted"})
        for r in default_routes()
    )

    router = build_router(
        RouterSettings(routes=routes), BASE, NoSpendMeter(), client_factory=lambda s, **k: object()
    )

    assert router._all_routes == ()  # the home box is off too: nothing to price


def test_a_built_router_charges_an_unreported_cost_at_the_models_price() -> None:
    class Port:
        def complete(self, messages, tools=None):
            return Completion("ok", (), "stop", "m", Usage(1_000_000, 100_000, 1.0, None, None))

    router = build_router(
        RouterSettings(routes=default_routes()), BASE, NoSpendMeter(),
        client_factory=lambda s, **k: Port(),
    )

    routed = router.complete([{"role": "user", "content": "hi"}])

    # luna: 1M prompt at 0.10 + 100k completion at 0.50 per Mtok
    assert routed.completion.usage.cost_usd == Decimal("0.150000")


# ── #85 review fix S2: no router without a spend meter ─────────────────────


def test_a_router_cannot_be_built_without_a_spend_meter() -> None:
    """Finding S2: `meter=None` gave a router with no cap across turns."""
    with pytest.raises(TypeError):
        build_router(RouterSettings(routes=default_routes()), BASE, client_factory=Recorder())  # type: ignore[call-arg]
