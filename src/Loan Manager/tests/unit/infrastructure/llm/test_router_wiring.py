"""#74 the router's settings, factory and spend meter. No network: the client
factory is replaced by a recorder, and the meter reads an in-memory SQLite."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from loan_manager.application.agent.llm_port import Completion, LLMConfigError, Usage
from loan_manager.application.agent.llm_router import RouteTier
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.application.interfaces.turn_recorder import TurnRecord
from loan_manager.config import SETTINGS_FILE
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.llm import pricing
from loan_manager.infrastructure.llm.router_factory import build_router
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
from loan_manager.infrastructure.repositories.sqlalchemy_turn_recorder import SqlAlchemyTurnRecorder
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

    router = build_router(RouterSettings(routes=default_routes()), BASE, client_factory=recorder)

    assert [(r.name, r.tier) for r in router._all_routes] == [
        ("openrouter-luna", RouteTier.PRIMARY), ("openrouter-sol", RouteTier.STEP_UP),
    ]
    assert recorder.built == [(PRIMARY_MODEL, None), (STEP_UP_MODEL, None)]


def test_allow_cloud_off_builds_no_cloud_client_and_needs_no_key() -> None:
    recorder = Recorder()

    router = build_router(
        RouterSettings(allow_cloud=False, routes=default_routes()), BASE, client_factory=recorder
    )

    assert router._all_routes == () and recorder.built == []


def test_an_enabled_local_route_is_built_without_a_key() -> None:
    recorder = Recorder()
    routes = tuple(r.model_copy(update={"enabled": True}) if r.tier is RouteTier.LOCAL else r
                   for r in default_routes())

    build_router(RouterSettings(allow_cloud=False, routes=routes), BASE, client_factory=recorder)

    assert recorder.built == [("local", "local-no-key")]


def test_a_cloud_route_without_a_key_name_is_a_config_error() -> None:
    routes = tuple(r.model_copy(update={"api_key_env": None}) if r.tier is RouteTier.PRIMARY else r
                   for r in default_routes())

    with pytest.raises(LLMConfigError):
        build_router(RouterSettings(routes=routes), BASE, client_factory=Recorder())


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


def _turn(turn_id: str, cost: Decimal | None) -> TurnRecord:
    completion = Completion("ok", (), "stop", "m", Usage(1, 1, 1.0, cost, None))
    return TurnRecord(
        "conv", turn_id, "pv", "q", TurnOutcome.ANSWERED, 1,
        (TraceEvent(TraceKind.FINAL, 1, 6, text="a", outcome=TurnOutcome.ANSWERED),),
        (completion,),
    )


def _record(factory, turn_id: str, cost: Decimal | None, when: datetime) -> None:
    SqlAlchemyTurnRecorder(factory, now=lambda: when).record(_turn(turn_id, cost))


def test_month_to_date_sums_this_months_recorded_costs_only(factory) -> None:
    _record(factory, "a", Decimal("1.25"), datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc))
    _record(factory, "b", Decimal("0.75"), datetime(2026, 12, 14, tzinfo=timezone.utc))
    _record(factory, "c", Decimal("9.00"), datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc))
    _record(factory, "d", None, datetime(2026, 12, 10, tzinfo=timezone.utc))

    total = SqlAlchemySpendMeter(factory, now=lambda: NOW).month_to_date_usd()

    assert total == Decimal("2.00")


def test_an_empty_month_is_zero(factory) -> None:
    assert SqlAlchemySpendMeter(factory, now=lambda: NOW).month_to_date_usd() == Decimal(0)
