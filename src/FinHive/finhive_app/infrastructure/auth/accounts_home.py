"""Where a ledger's accounts are, and what a reseeded demo ledger keeps (Q208 item 5).

Accounts (password hashes, the signing key) live in a data folder; memberships live in each
ledger. A demo ledger is a second ledger that `demo-reset` deletes and makes again. So its
accounts are kept beside it (its first owner is its own, and the real ledger's first start is
untouched), and a reseed carries its memberships over, or every sign-in would end in "no access".
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import insert, inspect, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from finhive_app import config
from finhive_app.infrastructure.auth.models import MembershipModel
from finhive_app.infrastructure.database.session import create_sqlite_engine
from finhive_app.infrastructure.repositories.sqlalchemy_meta_repo import (
    SqlAlchemySecurityMetaRepository,
)
from finhive_app.infrastructure.seed.demo_marker import holds_demo_marker

logger = logging.getLogger(__name__)

Rows = list[dict[str, Any]]


def accounts_data_dir(session_factory: Callable[[], Session]) -> Path:
    """The folder whose `auth/` holds the accounts of the open ledger: the data folder, except
    for a demo ledger kept somewhere else (its own folder)."""
    if (
        config.hosted_mode()
        or config.database_url_setting() is not None
        or config.DB_PATH.resolve() == config.DEFAULT_DB_PATH.resolve()
    ):
        return config.DATA_DIR
    session = session_factory()
    try:
        demo = holds_demo_marker(session)
    finally:
        session.close()
    return config.DB_PATH.parent if demo else config.DATA_DIR


class MembershipsUnreadable(RuntimeError):
    """The ledger being replaced has members that cannot be read. A fixed sentence."""


def read_memberships(db_path: Path) -> Rows:
    """Every membership row of the ledger at `db_path`, before it is replaced. None to keep when
    it has no such table; `MembershipsUnreadable` when they cannot be read, so the caller stops
    while the ledger is still there."""
    engine = create_sqlite_engine(db_path)
    try:
        with engine.connect() as connection:
            table = MembershipModel.__table__
            if not inspect(connection).has_table(table.name):
                return []
            # A ledger from before Alembic 0022 lacks its two columns: they get their defaults when
            # written. Any other missing column is damage, and the read below fails.
            there = {c["name"] for c in inspect(connection).get_columns(table.name)}
            newer = {"must_change_password", "signed_in_after"} - there
            wanted = select(*(c for c in table.columns if c.name not in newer))
            return [dict(r._mapping) for r in connection.execute(wanted)]
    except SQLAlchemyError as exc:
        logger.warning("memberships not read (%s)", type(exc).__name__)
        raise MembershipsUnreadable("its members could not be read") from None
    finally:
        engine.dispose()


def is_demo_file(db_path: Path) -> bool:
    """True when `db_path` is a ledger that carries the demo marker. A file that is no ledger,
    or cannot be read, is not one."""
    engine = create_sqlite_engine(db_path)
    try:
        with Session(engine) as session:
            return holds_demo_marker(session)
    except SQLAlchemyError:
        return False
    finally:
        engine.dispose()


def write_memberships(session_factory: Callable[[], Session], rows: Rows) -> None:
    if not rows:
        return
    with session_factory.begin() as session:  # type: ignore[attr-defined]
        session.execute(insert(MembershipModel), rows)
