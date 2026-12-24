"""Lane AUTHENV item 1 (H-Q5): the hosted service chooses its sign-in from the environment.

`FINHIVE_AUTH_PROVIDER=supabase` with `SUPABASE_URL` and `SUPABASE_ANON_KEY` selects Supabase in
hosted mode, and the environment wins over `data/settings.json` (the Cloud Run container has no
such file). Outside hosted mode, and in the throwaway demo, nothing here applies. The refusals are
one fixed sentence that names a setting and never a value.
"""

from __future__ import annotations

import json

import pytest
from finhive_app import config
from finhive_app.api import demo_ephemeral
from finhive_app.infrastructure.auth import settings as auth_settings
from finhive_app.infrastructure.auth.settings import (
    AuthConfigError,
    build_identity_provider,
    hosted_auth_problem,
    resolve_auth_settings,
)

URL = "https://leaky-project.supabase.test"
ANON = "anon-leaky-key-value"
LEAKS = (URL, "leaky-project", ANON)


def _env(**values: str) -> dict[str, str]:
    base = {config.HOSTED_ENV: "1"}
    base.update(values)
    return base


def _supabase_env(**over: str) -> dict[str, str]:
    values = {
        config.AUTH_PROVIDER_ENV: "supabase",
        config.SUPABASE_URL_ENV: URL,
        config.SUPABASE_ANON_KEY_ENV: ANON,
    }
    values.update(over)
    return _env(**values)


@pytest.fixture
def settings_file(tmp_path):
    def write(provider: str = "local") -> object:
        path = tmp_path / "settings.json"
        path.write_text(json.dumps({"auth": {"provider": provider}}), encoding="utf-8")
        return path

    return write


def test_the_environment_selects_supabase_in_hosted_mode(tmp_path):
    chosen = resolve_auth_settings(tmp_path / "no-such-settings.json", _supabase_env())
    assert chosen.provider == "supabase"
    assert chosen.supabase is not None and chosen.supabase.url == URL
    provider = build_identity_provider(chosen, tmp_path, _supabase_env())
    assert provider.name == "supabase"
    assert provider.issuer == f"{URL}/auth/v1"


def test_the_environment_wins_over_a_settings_file_that_says_local(settings_file):
    chosen = resolve_auth_settings(settings_file("local"), _supabase_env())
    assert chosen.provider == "supabase"


def test_a_trailing_slash_and_spaces_in_the_url_are_tolerated(tmp_path):
    env = _supabase_env(**{config.SUPABASE_URL_ENV: f"  {URL}/ "})
    assert resolve_auth_settings(tmp_path / "x.json", env).supabase.url == URL


def test_hosted_without_the_provider_variable_follows_settings_as_today(settings_file, tmp_path):
    assert resolve_auth_settings(settings_file("local"), _env()).provider == "local"
    assert resolve_auth_settings(tmp_path / "missing.json", _env()).provider == "local"
    blank = _env(**{config.AUTH_PROVIDER_ENV: "  "})
    assert resolve_auth_settings(settings_file("local"), blank).provider == "local"


def test_the_environment_can_choose_local_over_a_settings_file(settings_file):
    chosen = resolve_auth_settings(
        settings_file("supabase"), _env(**{config.AUTH_PROVIDER_ENV: "local"})
    )
    assert chosen.provider == "local"


@pytest.mark.parametrize(
    "missing",
    [config.SUPABASE_URL_ENV, config.SUPABASE_ANON_KEY_ENV],
)
@pytest.mark.parametrize("blank", ["absent", "empty", "spaces"])
def test_supabase_chosen_with_a_variable_missing_refuses_with_one_sentence(
    tmp_path, missing, blank
):
    env = _supabase_env()
    if blank == "absent":
        del env[missing]
    else:
        env[missing] = "" if blank == "empty" else "   "
    problem = hosted_auth_problem(env)
    assert problem is not None and missing in problem
    assert "\n" not in problem and problem.count(".") <= 1
    for leak in LEAKS:
        assert leak not in problem
    with pytest.raises(AuthConfigError) as refused:
        resolve_auth_settings(tmp_path / "x.json", env)
    assert str(refused.value) == problem


@pytest.mark.parametrize(
    "url",
    ["http://leaky-project.supabase.test", "leaky-project.supabase.test", "ftp://x.test"],
)
def test_a_url_that_is_not_https_is_refused_without_quoting_it(url):
    problem = hosted_auth_problem(_supabase_env(**{config.SUPABASE_URL_ENV: url}))
    assert problem is not None and config.SUPABASE_URL_ENV in problem
    assert url not in problem


def test_an_https_address_with_no_host_is_refused():
    for url in ("https://", "https:///"):
        assert hosted_auth_problem(_supabase_env(**{config.SUPABASE_URL_ENV: url})) is not None


def test_an_unknown_provider_name_is_refused_without_quoting_it():
    problem = hosted_auth_problem(_env(**{config.AUTH_PROVIDER_ENV: "okta-leaky"}))
    assert problem is not None and config.AUTH_PROVIDER_ENV in problem
    assert "okta-leaky" not in problem


def test_a_complete_supabase_setting_has_no_problem():
    assert hosted_auth_problem(_supabase_env()) is None
    assert hosted_auth_problem(_env()) is None  # nothing chosen: nothing to check


def test_the_throwaway_demo_keeps_local_sign_in(settings_file):
    env = _supabase_env(**{demo_ephemeral.DEMO_EPHEMERAL_ENV: "1"})
    assert resolve_auth_settings(settings_file("local"), env).provider == "local"
    assert hosted_auth_problem(env) is None  # even an incomplete Supabase setting is not read
    env.pop(config.SUPABASE_URL_ENV)
    assert hosted_auth_problem(env) is None


@pytest.mark.parametrize("hosted", [None, "0", "true", ""])
def test_outside_hosted_mode_the_variables_change_nothing(settings_file, hosted):
    env = _supabase_env()
    env.pop(config.HOSTED_ENV)
    if hosted is not None:
        env[config.HOSTED_ENV] = hosted
    assert resolve_auth_settings(settings_file("local"), env).provider == "local"
    assert hosted_auth_problem(env) is None
    half_set = {**env, config.SUPABASE_URL_ENV: ""}  # a half-set variable on a desktop
    assert hosted_auth_problem(half_set) is None


def test_the_demo_variable_name_in_config_is_the_one_the_demo_reads():
    assert config.DEMO_EPHEMERAL_ENV == demo_ephemeral.DEMO_EPHEMERAL_ENV


def test_the_module_reads_its_default_environment_from_the_process(monkeypatch, tmp_path):
    for name, value in _supabase_env().items():
        monkeypatch.setenv(name, value)
    assert auth_settings.resolve_auth_settings(tmp_path / "x.json").provider == "supabase"


ADMIN = "sb_secret_leaky-key-value"


def _service(settings, env):
    from finhive_app.infrastructure.auth.settings import build_password_service

    return build_password_service(settings, env)


def test_the_admin_key_is_optional_and_only_its_name_is_in_the_settings(tmp_path):
    env = _supabase_env()
    chosen = resolve_auth_settings(tmp_path / "x.json", env)
    assert _service(chosen, env).team_ready is False
    env[config.SUPABASE_SECRET_KEY_ENV] = f" {ADMIN}\n"
    chosen = resolve_auth_settings(tmp_path / "x.json", env)
    assert _service(chosen, env).team_ready is True
    assert ADMIN not in repr(chosen) and ADMIN not in repr(_service(chosen, env))


@pytest.mark.parametrize("wrong", [ANON, f" {ANON} ", "sb_publishable_leaky"])
def test_a_public_key_in_the_admin_keys_place_is_refused_with_one_sentence(tmp_path, wrong):
    env = _supabase_env(**{config.SUPABASE_SECRET_KEY_ENV: wrong})
    problem = hosted_auth_problem(env)
    assert problem is not None and config.SUPABASE_SECRET_KEY_ENV in problem
    assert not any(leak in problem for leak in (*LEAKS, "leaky"))
    with pytest.raises(AuthConfigError):
        resolve_auth_settings(tmp_path / "x.json", env)


def test_the_admin_key_is_not_read_outside_hosted_supabase_mode(tmp_path):
    path = tmp_path / "settings.json"
    block = {"provider": "supabase", "supabase": {"url": URL}}
    path.write_text(json.dumps({"auth": block}), encoding="utf-8")
    keys = {config.SUPABASE_ANON_KEY_ENV: ANON, config.SUPABASE_SECRET_KEY_ENV: ADMIN}
    for env in (keys, {**keys, config.HOSTED_ENV: "1"}):
        assert _service(resolve_auth_settings(path, env), env).team_ready is False


def test_local_sign_in_has_no_password_service(tmp_path):
    assert _service(resolve_auth_settings(tmp_path / "x.json", _env()), _env()) is None
