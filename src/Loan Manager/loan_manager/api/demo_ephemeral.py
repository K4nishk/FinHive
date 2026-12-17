"""The ephemeral demo start (lane DEMO-CLOUD, H-Q30): a hosted demo with no database server.

DEMO ONLY. It must not reach the pilot: the ledger lives on the container's disk and is gone
when Cloud Run starts a new instance. The pilot plan (H-Q25, H-Q26) stays: real data waits for
lane PG, H-FIX part 2 and the Part E gate.

With `FINHIVE_HOSTED=1` and `FINHIVE_DEMO_EPHEMERAL=1`, `start_runtime` calls `prepare()` first.
It seeds the same synthetic ledger that `run_windows.bat web demo` uses (`demo_seed.seed`, which
also writes the demo marker that lets T12 start the service) and the three demo accounts
(`auth.seed.seed`) into an EMPTY data folder. Then the normal start-up goes on as always.

Where each secret comes from (T4): the master key from `FINHIVE_KEY_VERSION` and
`FINHIVE_MASTER_KEY_V<n>` (never a key file made here, Q148); the demo accounts' password from
`FINHIVE_DEMO_PASSWORD`. Cloud Run maps both from Secret Manager. A refusal names the setting,
never a value. Outside hosted mode the switch does nothing.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from loan_manager import config
from loan_manager.api.lifecycle import StartupError, _refuse

DEMO_EPHEMERAL_ENV = "FINHIVE_DEMO_EPHEMERAL"
DEMO_PASSWORD_ENV = "FINHIVE_DEMO_PASSWORD"  # noqa: S105 - the NAME of a setting, not a secret

GO_LIVE_STEP = (
    "the ephemeral demo start cannot run with FINHIVE_GO_LIVE=1: the data would vanish at the "
    "next restart. Unset FINHIVE_DEMO_EPHEMERAL, or unset FINHIVE_GO_LIVE"
)
NO_PASSWORD_STEP = (
    f"the ephemeral demo start needs {DEMO_PASSWORD_ENV}: the password of the three demo "
    "accounts, at least 12 characters, from Secret Manager"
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

    from loan_manager.infrastructure.auth.local_provider import MIN_PASSWORD_LENGTH

    password = env.get(DEMO_PASSWORD_ENV, "")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise _refuse(NO_PASSWORD_STEP)

    from loan_manager.infrastructure.security.key_provider import (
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
        _seed(password)
    except StartupError:
        raise
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError: no value, no path
        raise _refuse("the demo ledger could not be seeded", exc) from None
    return True


def _seed(password: str) -> None:
    from pathlib import Path

    from sqlalchemy.orm import sessionmaker

    from loan_manager.container import Container
    from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
    from loan_manager.infrastructure.auth import seed as accounts
    from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider
    from loan_manager.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository
    from loan_manager.infrastructure.database.models import Base
    from loan_manager.infrastructure.database.session import create_sqlite_engine
    from loan_manager.infrastructure.seed.demo_fixture import FIXTURE_TODAY
    from loan_manager.infrastructure.seed.demo_seed import seed as seed_loans

    # The key ring from the environment, made active: the encrypted columns need it to write.
    Container().get_key_ring()

    db_path = Path(config.DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    engine = create_sqlite_engine(db_path)
    try:
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        seed_loans(sessions, today=FIXTURE_TODAY)  # 27 loans + the demo marker (T12)
        upgrade_to_head(engine)
        accounts.seed(
            LocalIdentityProvider(Path(config.DATA_DIR) / "auth", sessions),
            SqlAlchemyMembershipRepository(sessions),
            _the_one_password(password),  # from the environment, for the three accounts
            org_name="FinHive demo",
            out=lambda _message: None,
        )
    finally:
        engine.dispose()


def _the_one_password(password: str):
    """The `ask_password` the account seed calls: always the one password. A short one would make
    the seed ask again for ever, so it raises instead (`prepare` has already checked it)."""
    from loan_manager.infrastructure.auth.local_provider import MIN_PASSWORD_LENGTH

    def ask(_prompt: str) -> str:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError("demo password too short")
        return password

    return ask
