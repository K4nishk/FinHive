"""Alembic for the desktop ledger (ARB D-19 item 13), the smallest wiring.

The ledger's older tables still come from `Base.metadata.create_all` (see
`DatabaseSession.initialize`). Alembic starts here, with `memberships`. Run
`upgrade_to_head(engine)`; there is no alembic.ini.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Engine

SCRIPT_LOCATION = Path(__file__).parent


def _config(connection) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    cfg.attributes["connection"] = connection
    return cfg


def upgrade_to_head(engine: Engine) -> None:
    with engine.begin() as connection:
        command.upgrade(_config(connection), "head")


def pending_upgrade(engine: Engine) -> tuple[str, str] | None:
    """`(from, to)` when the ledger is a file with tables and Alembic has a revision still to
    run, else None. Each end is the revision's number (`0004`), or `base` for a ledger that was
    never stamped. A fresh or in-memory ledger has nothing worth copying, so it gives None."""
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import inspect

    database = engine.url.database
    if not database or database == ":memory:":
        return None
    with engine.connect() as connection:
        if not (set(inspect(connection).get_table_names()) - {"alembic_version"}):
            return None
        current = MigrationContext.configure(connection).get_current_revision()
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    if current == head:
        return None
    return (_short(current), _short(head))


def _short(revision: str | None) -> str:
    return revision.split("_", 1)[0] if revision else "base"


def upgrade_to(engine: Engine, revision: str) -> None:
    """Upgrade to `revision` and no further (a migration's own test starts from the one before)."""
    with engine.begin() as connection:
        command.upgrade(_config(connection), revision)


def downgrade_to(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        command.downgrade(_config(connection), revision)
