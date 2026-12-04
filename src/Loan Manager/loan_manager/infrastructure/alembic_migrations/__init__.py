"""Alembic for the desktop ledger (ARB D-19 item 13), the smallest wiring.

The ledger's older tables still come from `Base.metadata.create_all` (see
`DatabaseSession.initialize`). Alembic starts here, with `memberships`. Run
`upgrade_to_head(engine)`; there is no alembic.ini.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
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


def upgrade_to(engine: Engine, revision: str) -> None:
    """Upgrade to `revision` and no further (a migration's own test starts from the one before)."""
    with engine.begin() as connection:
        command.upgrade(_config(connection), revision)


def downgrade_to(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        command.downgrade(_config(connection), revision)
