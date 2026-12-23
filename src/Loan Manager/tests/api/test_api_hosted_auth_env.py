"""Lane AUTHENV item 1 (H-Q5): the hosted start-up and the sign-in the environment chooses.

A hosted start with `FINHIVE_AUTH_PROVIDER=supabase` and a variable missing refuses with one fixed
sentence, before it opens or writes anything. With all three set the service signs people in with
Supabase, whatever `data/settings.json` says (the container has none). The throwaway demo and the
desktop keep local sign-in. No real Supabase: the provider is only built here, never called.
"""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import lifecycle
from loan_manager.api.app import create_app, service_routers
from loan_manager.api.lifecycle import StartupError

HOST = "finhive-api-abc123-el.a.run.app"
URL = "https://leaky-project.supabase.test"
ANON = "anon-leaky-key-value"


@pytest.fixture
def env(monkeypatch):
    for name in (
        config.HOSTED_ENV,
        config.ALLOWED_HOSTS_ENV,
        config.PROXY_KEY_ENV,
        config.GO_LIVE_ENV,
        config.PUBLIC_ORIGIN_ENV,
        config.AUTH_PROVIDER_ENV,
        config.SUPABASE_URL_ENV,
        config.SUPABASE_ANON_KEY_ENV,
        config.DEMO_EPHEMERAL_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(b"\x42" * 32).decode())

    def set_up(**values: str) -> None:
        for name, value in values.items():
            monkeypatch.setenv(name, value)

    return set_up


def _hosted(env, **extra: str) -> None:
    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=HOST,
        FINHIVE_PROXY_KEY="k" * 20,
        FINHIVE_GO_LIVE="1",  # a fresh ledger: T12 is not what is tested here
        **extra,
    )


def _provider_name() -> str:
    with TestClient(create_app(extra_routers=service_routers())) as client:
        return client.app.state.container.identity_provider().name


@pytest.mark.parametrize("missing", ["SUPABASE_URL", "SUPABASE_ANON_KEY"])
def test_a_hosted_start_with_supabase_chosen_and_a_variable_missing_refuses(env, missing):
    values = {"FINHIVE_AUTH_PROVIDER": "supabase", "SUPABASE_URL": URL, "SUPABASE_ANON_KEY": ANON}
    del values[missing]
    _hosted(env, **values)
    with pytest.raises(StartupError) as refused:
        _provider_name()
    text = str(refused.value)
    assert missing in text and "\n" not in text
    assert URL not in text and ANON not in text and "leaky" not in text
    assert not config.DB_PATH.exists()  # refused before the ledger was opened


def test_a_hosted_start_with_an_unknown_provider_name_refuses(env):
    _hosted(env, FINHIVE_AUTH_PROVIDER="okta-leaky")
    with pytest.raises(StartupError) as refused:
        _provider_name()
    assert "FINHIVE_AUTH_PROVIDER" in str(refused.value) and "okta-leaky" not in str(refused.value)
    assert not config.DB_PATH.exists()


def test_a_hosted_start_with_all_three_signs_in_with_supabase(env):
    _hosted(env, FINHIVE_AUTH_PROVIDER="supabase", SUPABASE_URL=URL, SUPABASE_ANON_KEY=ANON)
    assert _provider_name() == "supabase"


def test_a_go_live_start_with_no_provider_chosen_refuses_before_the_ledger(env):
    # Fail closed (handoff 2026-12-19 step 2): a forgotten FINHIVE_AUTH_PROVIDER on the pilot
    # would run local sign-in with no accounts, so nobody could sign in and the log said nothing.
    _hosted(env)
    with pytest.raises(StartupError) as refused:
        _provider_name()
    text = str(refused.value)
    assert text == lifecycle.GO_LIVE_NEEDS_PROVIDER_STEP
    assert "FINHIVE_AUTH_PROVIDER" in text and "\n" not in text
    assert not config.DB_PATH.exists()  # refused before the ledger was opened


def test_a_go_live_start_with_a_blank_provider_refuses_too(env):
    _hosted(env, FINHIVE_AUTH_PROVIDER="   ")
    with pytest.raises(StartupError) as refused:
        _provider_name()
    assert str(refused.value) == lifecycle.GO_LIVE_NEEDS_PROVIDER_STEP


def test_a_go_live_start_that_chooses_local_refuses_too(env):
    # Q201 (owner, 2026-12-19): go-live is Supabase sign-in only. Local accounts on Cloud Run
    # would live on a disk that is lost at each start.
    _hosted(env, FINHIVE_AUTH_PROVIDER="local")
    with pytest.raises(StartupError) as refused:
        _provider_name()
    assert str(refused.value) == lifecycle.GO_LIVE_NEEDS_PROVIDER_STEP
    assert not config.DB_PATH.exists()


def test_local_sign_in_still_starts_before_go_live_on_demo_data(env, monkeypatch):
    from loan_manager.infrastructure.seed import demo_marker

    monkeypatch.setattr(demo_marker, "holds_demo_marker", lambda session: True)  # staging, demo book
    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=HOST,
        FINHIVE_PROXY_KEY="k" * 20,
        FINHIVE_AUTH_PROVIDER="local",
    )
    assert _provider_name() == "local"


def test_a_hosted_start_before_go_live_keeps_the_settings_file_default(env):
    # Before go-live the service starts only on demo data (T12); a fresh ledger is not demo data,
    # so the refusal here is T12's, never the provider one.
    env(FINHIVE_HOSTED="1", FINHIVE_ALLOWED_HOSTS=HOST, FINHIVE_PROXY_KEY="k" * 20)
    with pytest.raises(StartupError) as refused:
        _provider_name()
    assert str(refused.value) == lifecycle.NOT_DEMO_STEP


def test_the_throwaway_demo_keeps_local_sign_in_with_supabase_variables_set(env, monkeypatch):
    from loan_manager.api import demo_ephemeral

    monkeypatch.setattr(demo_ephemeral, "prepare", lambda env=None: False)  # the seed is not tested
    _hosted(
        env,
        FINHIVE_AUTH_PROVIDER="supabase",
        SUPABASE_URL=URL,
        SUPABASE_ANON_KEY=ANON,
        FINHIVE_DEMO_EPHEMERAL="1",
    )
    assert _provider_name() == "local"


def test_the_desktop_headless_run_ignores_the_variables(env):
    env(FINHIVE_AUTH_PROVIDER="supabase")  # not hosted: nothing is read
    assert _provider_name() == "local"
