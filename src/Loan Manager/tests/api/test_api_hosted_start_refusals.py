"""Lane DEMO-CLOUD, review items B1 and S1 (H-FIX part 1 Opus review): what the hosted service refuses.

The headless app (`create_app`, so the module-level `app` that `uvicorn loan_manager.api.app:app`
serves) must not start in hosted mode with no allowed hosts (B1, T1) or with no proxy key (S1, T3:
every user would share one rate-limit bucket). It refuses with a plain message before it opens or
writes anything. With both set, an unlisted Host never reaches a route, the purge route included.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import lifecycle
from loan_manager.api.app import HOSTED_NO_HOSTS, create_app, service_routers
from loan_manager.api.lifecycle import StartupError

HOST = "finhive-api-abc123-el.a.run.app"


@pytest.fixture
def env(monkeypatch):
    for name in (
        config.HOSTED_ENV,
        config.ALLOWED_HOSTS_ENV,
        config.PROXY_KEY_ENV,
        config.GO_LIVE_ENV,
    ):
        monkeypatch.delenv(name, raising=False)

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


def test_with_hosts_and_a_proxy_key_it_starts(env):
    env(
        FINHIVE_HOSTED="1",
        FINHIVE_ALLOWED_HOSTS=HOST,
        FINHIVE_PROXY_KEY="k" * 20,
        FINHIVE_GO_LIVE="1",  # a fresh ledger: T12 is not what is tested here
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
