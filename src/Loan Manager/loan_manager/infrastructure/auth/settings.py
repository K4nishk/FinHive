"""Typed `auth` block of data/settings.json, and the provider factory."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from loan_manager.application.interfaces.identity import IdentityProvider


class AuthConfigError(Exception):
    """The auth settings name a provider that cannot be built."""


class SupabaseSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    url: str
    anon_key_env: str = "SUPABASE_ANON_KEY"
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


def build_identity_provider(
    settings: AuthSettings,
    data_dir: Path,
    env: Mapping[str, str] | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> IdentityProvider:
    env = os.environ if env is None else env
    if settings.provider == "local":
        from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider

        if session_factory is None:
            raise AuthConfigError("the local provider needs a ledger session factory")
        return LocalIdentityProvider(Path(data_dir) / "auth", session_factory)
    if settings.provider == "supabase":
        from loan_manager.infrastructure.auth.supabase_provider import SupabaseIdentityProvider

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
