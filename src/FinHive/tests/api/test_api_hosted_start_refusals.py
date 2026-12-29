"""Lane DEMO-CLOUD, review items B1 and S1 (H-FIX part 1 Opus review): hosted start-up refusals.

The headless app (`create_app`, so the module-level `app` that `uvicorn finhive_app.api.app:app`
serves) must not start in hosted mode with no allowed hosts (B1, T1) or with no proxy key (S1, T3:
every user would share one rate-limit bucket). It refuses with a plain message before it opens or
writes anything. With both set, an unlisted Host never reaches a route, the purge route included.
"""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api import lifecycle
from finhive_app.api.app import HOSTED_NO_HOSTS, create_app, service_routers
from finhive_app.api.lifecycle import StartupError

HOST = "finhive-api-abc123-el.a.run.app"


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
    ):
        monkeypatch.delenv(name, raising=False)

    # hosted mode takes its master key from the environment and never makes one (STACK-FIX 2)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(b"\x42" * 32).decode())

    def set_up(**values: str) -> None:
        for name, value in values.items():
            monkeypatch.setenv(name, value)

    return set_up


def _start() -> None:
    with TestClient(create_app(extra_routers=service_routers())):
        pass


def test_hosted_mode_with_no_allowed_hosts_refuses_to_start_and_writes_nothing(env):
    env(FINHIVE_HOSTED="1", FINHIVE_PROXY_KEY="k" * 20)
    with pytest.raises(StartupError) as refused:
        _start()
    assert str(refused.value) == HOSTED_NO_HOSTS
    assert "FINHIVE_ALLOWED_HOSTS" in str(refused.value)
    assert not config.DB_PATH.exists()


def test_hosted_mode_with_only_blank_allowed_hosts_refuses_too(env):
    env(FINHIVE_HOSTED="1", FINHIVE_PROXY_KEY="k" * 20, FINHIVE_ALLOWED_HOSTS=" , ,")
    with pytest.raises(StartupError) as refused:
        _start()
    assert str(refused.value) == HOSTED_NO_HOSTS


def test_hosted_mode_with_no_proxy_key_refuses_to_start_with_a_plain_message(env):
    env(FINHIVE_HOSTED="1", FINHIVE_ALLOWED_HOSTS=HOST)
    with pytest.raises(StartupError) as refused:
        _start()
    assert "FINHIVE_PROXY_KEY" in str(refused.value)
    assert str(refused.value) == lifecycle.NO_PROXY_KEY_STEP
    assert not config.DB_PATH.exists()


def test_a_blank_proxy_key_counts_as_none(env):
    env(FINHIVE_HOSTED="1", FINHIVE_ALLOWED_HOSTS=HOST, FINHIVE_PROXY_KEY="   ")
    with pytest.raises(StartupError) as refused:
        _start()
    assert "FINHIVE_PROXY_KEY" in str(refused.value)


def test_a_proxy_key_short_enough_to_guess_refuses_and_is_not_shown(env):
    env(FINHIVE_HOSTED="1", FINHIVE_ALLOWED_HOSTS=HOST, FINHIVE_PROXY_KEY="short-key-15-ch")
    with pytest.raises(StartupError) as refused:
        _start()
    assert str(refused.value) == lifecycle.SHORT_PROXY_KEY_STEP
    assert "FINHIVE_PROXY_KEY" in str(refused.value) and "short-key" not in str(refused.value)
    assert not config.DB_PATH.exists()


def test_with_hosts_and_a_proxy_key_it_starts(env):
    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=HOST,
        FINHIVE_PROXY_KEY="k" * 20,
        FINHIVE_GO_LIVE="1",  # a fresh ledger: T12 is not what is tested here
        # go-live signs in with Supabase only (Q201); built, never called, in these tests
        FINHIVE_AUTH_PROVIDER="supabase",
        SUPABASE_URL="https://project.supabase.test",
        SUPABASE_ANON_KEY="anon-fake-key-value",
    )
    _start()  # does not raise


def test_an_unlisted_host_never_reaches_the_purge_route(env):
    env(FINHIVE_HOSTED="1", FINHIVE_ALLOWED_HOSTS=HOST, FINHIVE_PROXY_KEY="k" * 20)
    app = create_app(extra_routers=service_routers())
    evil = TestClient(app, base_url="http://evil.example")
    got = evil.post("/api/internal/purge")
    assert got.status_code == 400 and got.json()["code"] == "bad_host"
    listed = TestClient(app, base_url=f"http://{HOST}").post("/api/internal/purge")
    assert listed.status_code != 400  # a listed host reaches the route (it answers for itself)


def test_outside_hosted_mode_neither_setting_is_needed(env):
    _start()  # the desktop's headless run: as always


# ---- a wrong FINHIVE_PUBLIC_ORIGIN refuses to start (lane HFIX-FU, democloud N3) --------------

PAGES = "https://finhive-demo.pages.dev"
BAD_ORIGINS = [
    "https://finhive-demo.pages.dev:443",  # a port, even the default one
    "https://finhive-demo.pages.dev:8443",
    "https://finhive-demo.pages.dev/",  # a trailing slash
    "https://finhive-demo.pages.dev/app",  # a path
    "https://finhive-demo.pages.dev?x=1",
    "http://finhive-demo.pages.dev",  # not https
    "finhive-demo.pages.dev",  # no scheme
    "https://user@finhive-demo.pages.dev",
    "https://",
    "javascript:alert(1)",
]


def _hosted(env, **extra: str) -> None:
    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=HOST,
        FINHIVE_PROXY_KEY="k" * 20,
        FINHIVE_GO_LIVE="1",  # a fresh ledger: T12 is not what is tested here
        # go-live signs in with Supabase only (Q201); built, never called, in these tests
        FINHIVE_AUTH_PROVIDER="supabase",
        SUPABASE_URL="https://project.supabase.test",
        SUPABASE_ANON_KEY="anon-fake-key-value",
        **extra,
    )


@pytest.mark.parametrize("bad", BAD_ORIGINS)
def test_a_wrong_public_origin_refuses_to_start_and_names_the_setting_not_the_value(env, bad):
    _hosted(env, FINHIVE_PUBLIC_ORIGIN=bad)
    with pytest.raises(StartupError) as refused:
        _start()
    assert str(refused.value) == lifecycle.WRONG_PUBLIC_ORIGIN_STEP
    assert "FINHIVE_PUBLIC_ORIGIN" in str(refused.value)
    assert not config.DB_PATH.exists()  # a fixed sentence (compared above): no value in it


@pytest.mark.parametrize("good", [PAGES, " " + PAGES + " ", "https://Finhive-Demo.Pages.Dev"])
def test_a_bare_https_origin_starts(env, good):
    _hosted(env, FINHIVE_PUBLIC_ORIGIN=good)
    _start()  # does not raise


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_an_unset_or_blank_public_origin_keeps_todays_behaviour(env, blank):
    _hosted(env, **({} if blank is None else {"FINHIVE_PUBLIC_ORIGIN": blank}))
    _start()  # does not raise


def test_outside_hosted_mode_a_wrong_public_origin_is_ignored(env):
    env(FINHIVE_PUBLIC_ORIGIN="https://finhive-demo.pages.dev:443")
    _start()  # the desktop's headless run: as always
