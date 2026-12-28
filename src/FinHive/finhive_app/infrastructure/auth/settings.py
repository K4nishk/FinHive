"""Typed `auth` block of data/settings.json, and the provider factory."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from finhive_app import config
from finhive_app.application.interfaces.identity import IdentityProvider, PasswordService


class AuthConfigError(Exception):
    """The auth settings name a provider that cannot be built."""


class SupabaseSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    url: str
    anon_key_env: str = "SUPABASE_ANON_KEY"
    secret_key_env: str | None = None  # the admin key's setting; hosted Supabase mode only (Q230)
    audience: str = "authenticated"


class AuthSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    provider: str = "local"
    supabase: SupabaseSettings | None = Field(default=None)


def load_auth_settings(path: Path) -> AuthSettings:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return AuthSettings()
    return AuthSettings(**data.get("auth", {}))


def hosted_auth_problem(env: Mapping[str, str] | None = None) -> str | None:
    """One fixed sentence when the environment's sign-in choice cannot be used, else None.
    Only hosted mode (and not the throwaway demo) reads it. It names a setting, never a value."""
    env = os.environ if env is None else env
    chosen = config.hosted_auth_provider(env)
    if chosen is None or chosen == "local":
        return None
    if chosen != "supabase":
        return f"{config.AUTH_PROVIDER_ENV} must be supabase or local"
    url = env.get(config.SUPABASE_URL_ENV, "").strip()
    if not url:
        return f"{config.AUTH_PROVIDER_ENV}=supabase needs {config.SUPABASE_URL_ENV}"
    if not env.get(config.SUPABASE_ANON_KEY_ENV, "").strip():
        return f"{config.AUTH_PROVIDER_ENV}=supabase needs {config.SUPABASE_ANON_KEY_ENV}"
    if not url.lower().startswith("https://") or not url[len("https://") :].strip("/"):
        return f"{config.SUPABASE_URL_ENV} must be an https:// address"
    secret = env.get(config.SUPABASE_SECRET_KEY_ENV, "").strip()
    if secret and (
        secret == env[config.SUPABASE_ANON_KEY_ENV].strip()
        or secret.startswith("sb_publishable_")
    ):
        return f"{config.SUPABASE_SECRET_KEY_ENV} must be the secret key, not the public one"
    return None


def resolve_auth_settings(path: Path, env: Mapping[str, str] | None = None) -> AuthSettings:
    """The auth settings the service runs with: in hosted mode the environment's choice
    (`FINHIVE_AUTH_PROVIDER`) wins over settings.json; otherwise settings.json, as always."""
    env = os.environ if env is None else env
    chosen = config.hosted_auth_provider(env)
    if chosen is None:
        return load_auth_settings(path)
    problem = hosted_auth_problem(env)
    if problem is not None:
        raise AuthConfigError(problem)
    if chosen == "local":
        return AuthSettings(provider="local")
    url = env[config.SUPABASE_URL_ENV].strip().rstrip("/")
    return AuthSettings(
        provider="supabase",
        supabase=SupabaseSettings(
            url=url,
            anon_key_env=config.SUPABASE_ANON_KEY_ENV,
            secret_key_env=config.SUPABASE_SECRET_KEY_ENV,
        ),
    )


def build_identity_provider(
    settings: AuthSettings,
    data_dir: Path,
    env: Mapping[str, str] | None = None,
    session_factory: Callable[[], Session] | None = None,
    derive_key: Callable[[bytes], bytes] | None = None,
) -> IdentityProvider:
    env = os.environ if env is None else env
    if settings.provider == "local":
        from finhive_app.infrastructure.auth.local_provider import LocalIdentityProvider

        if session_factory is None:
            raise AuthConfigError("the local provider needs a ledger session factory")
        return LocalIdentityProvider(
            Path(data_dir) / "auth", session_factory, derive_key=derive_key
        )
    if settings.provider == "supabase":
        from finhive_app.infrastructure.auth.supabase_provider import SupabaseIdentityProvider

        if settings.supabase is None:
            raise AuthConfigError("auth.supabase block is missing")
        anon_key = env.get(settings.supabase.anon_key_env, "")
        if not anon_key:
            raise AuthConfigError(
                f"environment variable {settings.supabase.anon_key_env} is not set"
            )
        return SupabaseIdentityProvider(
            settings.supabase.url, anon_key, audience=settings.supabase.audience
        )
    raise AuthConfigError(f"unknown auth.provider {settings.provider!r}")


def build_password_service(
    settings: AuthSettings, env: Mapping[str, str] | None = None
) -> PasswordService | None:
    """Passwords and accounts at Supabase, or None for local sign-in (Q230). Call it after
    `build_identity_provider`, which refuses settings that cannot be used."""
    env = os.environ if env is None else env
    if settings.provider != "supabase" or settings.supabase is None:
        return None
    from finhive_app.infrastructure.auth.supabase_accounts import SupabasePasswordService

    admin_key = None
    # Not from settings.json either: only the hosted environment names the admin key.
    if settings.supabase.secret_key_env and config.hosted_auth_provider(env) == "supabase":
        admin_key = env.get(settings.supabase.secret_key_env, "").strip() or None
    return SupabasePasswordService(
        settings.supabase.url, env.get(settings.supabase.anon_key_env, ""), admin_key
    )
