"""The ephemeral demo start (lane DEMO-CLOUD, H-Q30): a hosted demo with no database server.

DEMO ONLY. It must not reach the pilot: the ledger lives on the container's disk and is gone
when Cloud Run starts a new instance. The pilot plan (H-Q25, H-Q26) stays: real data waits for
lane PG, H-FIX part 2 and the Part E gate.

In hosted mode with `FINHIVE_DEMO_EPHEMERAL=1`, `start_runtime` calls `prepare()` first.
It seeds the same synthetic ledger that `run_windows.bat web demo` uses (`demo_seed.seed`, which
also writes the demo marker that lets T12 start the service) and the three demo accounts
(`auth.seed.seed`) into an EMPTY data folder. Then the normal start-up goes on as always.

Where each secret comes from (T4): the master key from `FINHIVE_KEY_VERSION` and
`FINHIVE_MASTER_KEY_V<n>` (never a key file made here, Q148); the demo accounts' password from
`FINHIVE_DEMO_PASSWORD` for all three accounts, or one password per role from
`FINHIVE_DEMO_PASSWORD_OWNER`, `_BOOKKEEPER` and `_VIEWER` (all three, or none: a partial set is
a refusal; with none set the shared one is used, as before). Cloud Run maps them from Secret
Manager. A refusal names the setting,
never a value. Outside hosted mode the switch does nothing.

Everyone who has the link and the password uses the same three accounts, so no visitor may change
the password of one or switch one off: the next person could not sign in (`SharedAccountsGuard`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi.concurrency import run_in_threadpool

from finhive_app import config
from finhive_app.api.errors import problem_response
from finhive_app.api.lifecycle import StartupError, _refuse
from finhive_app.api.middleware import SECURITY_HEADERS

DEMO_EPHEMERAL_ENV = "FINHIVE_DEMO_EPHEMERAL"
DEMO_PASSWORD_ENV = "FINHIVE_DEMO_PASSWORD"  # noqa: S105 - the NAME of a setting, not a secret
# One password per demo role (democloud S3): a viewer's password must not open the owner account.
DEMO_ROLE_PASSWORD_ENVS: dict[str, str] = {  # noqa: S105 - NAMES of settings, not secrets
    "owner@finhive.local": "FINHIVE_DEMO_PASSWORD_OWNER",
    "bookkeeper@finhive.local": "FINHIVE_DEMO_PASSWORD_BOOKKEEPER",
    "viewer@finhive.local": "FINHIVE_DEMO_PASSWORD_VIEWER",
}

GO_LIVE_STEP = (
    "the ephemeral demo start cannot run with FINHIVE_GO_LIVE=1: the data would vanish at the "
    "next restart. Unset FINHIVE_DEMO_EPHEMERAL, or unset FINHIVE_GO_LIVE"
)
NO_PASSWORD_STEP = (
    f"the ephemeral demo start needs {DEMO_PASSWORD_ENV}: the password of the three demo "
    "accounts, at least 12 characters, from Secret Manager"
)
PARTIAL_PASSWORDS_STEP = (
    "the ephemeral demo start reads one password per role from "
    + ", ".join(DEMO_ROLE_PASSWORD_ENVS.values())
    + ": set all three, or none (then "
    + DEMO_PASSWORD_ENV
    + " is used for all three)"
)
SHORT_ROLE_PASSWORD_STEP = (
    "each of " + ", ".join(DEMO_ROLE_PASSWORD_ENVS.values()) + " must be at least 12 characters"
)
NO_KEY_STEP = (
    "the ephemeral demo start needs the master key in the environment "
    "(FINHIVE_KEY_VERSION and FINHIVE_MASTER_KEY_V<n>): it never makes a key file"
)
NOT_EMPTY_STEP = "the ephemeral demo start needs an empty data folder: a ledger is already there"


def demo_ephemeral(env: Mapping[str, str] | None = None) -> bool:
    """True only in hosted mode with `FINHIVE_DEMO_EPHEMERAL` exactly "1"."""
    env = os.environ if env is None else env
    return config.hosted_mode(env) and env.get(DEMO_EPHEMERAL_ENV, "").strip() == "1"


def prepare(env: Mapping[str, str] | None = None) -> bool:
    """Seed the demo ledger and the demo accounts when the ephemeral demo start is on. Returns
    True when it seeded, False when the switch is off (nothing is read, nothing is written).
    Raises `StartupError` (a fixed sentence, no value) when it must not run."""
    env = os.environ if env is None else env
    if not demo_ephemeral(env):
        return False
    if config.go_live(env):
        raise _refuse(GO_LIVE_STEP)

    from finhive_app.infrastructure.auth.local_provider import MIN_PASSWORD_LENGTH

    passwords = demo_passwords(env, MIN_PASSWORD_LENGTH)

    from finhive_app.infrastructure.security.key_provider import (
        KeyConfigurationError,
        load_keys,
    )

    try:
        load_keys(env)
    except KeyConfigurationError as exc:
        raise _refuse(NO_KEY_STEP, exc) from None

    db_path = config.DB_PATH
    if db_path.exists() and db_path.stat().st_size > 0:
        raise _refuse(NOT_EMPTY_STEP)

    try:
        _seed(passwords)
    except StartupError:
        raise
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError: no value, no path
        raise _refuse("the demo ledger could not be seeded", exc) from None
    return True


def demo_passwords(env: Mapping[str, str], minimum: int) -> dict[str, str]:
    """The password of each demo account (email to password). All three role variables set: one
    each. None set: `FINHIVE_DEMO_PASSWORD` for all three, as before. Some set: a refusal naming
    the settings. A too-short password is a refusal that names the setting, never the value."""
    own = {email: env.get(name, "") for email, name in DEMO_ROLE_PASSWORD_ENVS.items()}
    given = [email for email, value in own.items() if value]
    if given and len(given) != len(own):
        raise _refuse(PARTIAL_PASSWORDS_STEP)
    if given:
        if any(len(value) < minimum for value in own.values()):
            raise _refuse(SHORT_ROLE_PASSWORD_STEP)
        return own
    shared = env.get(DEMO_PASSWORD_ENV, "")
    if len(shared) < minimum:
        raise _refuse(NO_PASSWORD_STEP)
    return dict.fromkeys(own, shared)


def _seed(passwords: dict[str, str]) -> None:
    from pathlib import Path

    from sqlalchemy.orm import sessionmaker

    from finhive_app.container import Container
    from finhive_app.infrastructure.alembic_migrations import upgrade_to_head
    from finhive_app.infrastructure.auth import seed as accounts
    from finhive_app.infrastructure.auth.local_provider import LocalIdentityProvider
    from finhive_app.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository
    from finhive_app.infrastructure.database.models import Base
    from finhive_app.infrastructure.database.session import create_sqlite_engine
    from finhive_app.infrastructure.seed.demo_fixture import FIXTURE_TODAY
    from finhive_app.infrastructure.seed.demo_seed import seed_demo_book

    # The key ring from the environment, made active: the encrypted columns need it to write.
    Container().get_key_ring()

    db_path = Path(config.DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    engine = create_sqlite_engine(db_path)
    try:
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        # 31 securities, one Pending report, the demo marker (T12)
        seed_demo_book(sessions, today=FIXTURE_TODAY)
        upgrade_to_head(engine)
        accounts.seed(
            LocalIdentityProvider(Path(config.DATA_DIR) / "auth", sessions),
            SqlAlchemyMembershipRepository(sessions),
            _passwords_by_account(passwords),  # from the environment, one per account
            org_name="FinHive demo",
            out=lambda _message: None,
        )
    finally:
        engine.dispose()


def _passwords_by_account(passwords: dict[str, str]):
    """The `ask_password` the account seed calls: it asks `Password for <email> (<role>): ` and
    then `Again: `, and gets that account's password both times. A prompt for an account that is
    not in the table raises (the seed would otherwise ask again for ever)."""
    current: list[str] = []

    def ask(prompt: str) -> str:
        if prompt.startswith("Password for "):
            current[:] = [email for email in passwords if f"Password for {email} " in prompt]
        if not current:
            raise ValueError("no demo password for this account")
        return passwords[current[0]]

    return ask


_OWN_PASSWORD = frozenset({"/api/account/password", "/api/account/password/saved"})
_TEAM_CHANGE = re.compile(r"/api/account/team/([^/]+)/(?:password|off)")


class SharedAccountsGuard:
    """ASGI middleware for the demo: 403 for a change to the sign-in of one of its three shared
    accounts. A member that a visitor adds is not shared, so the team screen can still be shown."""

    def __init__(self, app: Callable[..., Awaitable[None]], container: Any) -> None:
        self.app = app
        self._container = container

    def _names_a_shared_account(self, path: str, headers: Mapping[bytes, bytes]) -> bool:
        from finhive_app.application.interfaces.identity import InvalidTokenError

        provider = self._container.identity_provider()
        if path in _OWN_PASSWORD:
            scheme, _, token = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
            try:
                email = provider.verify(token.strip()).email if scheme.lower() == "bearer" else None
            except InvalidTokenError:
                return False  # the route answers 401
        else:
            team = _TEAM_CHANGE.fullmatch(path)
            email = provider.email_of(team[1]) if team else None
        return email in DEMO_ROLE_PASSWORD_ENVS

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        path = str(scope.get("path", ""))
        if (
            scope["type"] == "http"
            and scope.get("method") == "POST"
            and (path in _OWN_PASSWORD or _TEAM_CHANGE.fullmatch(path))
            and await run_in_threadpool(
                self._names_a_shared_account, path, dict(scope.get("headers", ()))
            )
        ):
            refusal = problem_response(
                403,
                "demo_account_fixed",
                "Everyone uses this demo account, so it cannot be changed",
                headers=SECURITY_HEADERS,
            )
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)
