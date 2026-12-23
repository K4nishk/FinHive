"""The marker that says a ledger holds demo data (lane H-FIX1, H1 threat T12; decision H-Q1).

The demo seed writes it; the hosted service reads it at start-up and refuses a ledger without it
until the owner sets the go-live setting (`FINHIVE_GO_LIVE`, guide Part E). It is one row in
`security_meta`, the table of per-month reference counters, under a key no `YYYY-MM` month can equal,
so it needs no migration, goes through the repository and travels with the ledger on SQLite or
Postgres alike. Nothing reads it as a month.
"""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from loan_manager.domain.repositories.security_meta_repository import ISecurityMetaRepository

DEMO_MARKER_KEY = "demo"


def mark_demo_ledger(security_meta: ISecurityMetaRepository) -> None:
    security_meta.raise_last_order(DEMO_MARKER_KEY, 1)


def is_demo_ledger(security_meta: ISecurityMetaRepository) -> bool:
    return bool(security_meta.get_last_order(DEMO_MARKER_KEY))


def holds_demo_marker(session: Session) -> bool:
    """`is_demo_ledger` for a ledger that may not be upgraded yet: before Alembic 0018 the
    counters are in `loan_meta`. No counter table at all: not a demo ledger."""
    connection = session.connection()
    for table in ("security_meta", "loan_meta"):
        if inspect(connection).has_table(table):
            query = text(f"SELECT last_order FROM {table} WHERE year_month = :key")  # noqa: S608 - two fixed names
            if connection.execute(query, {"key": DEMO_MARKER_KEY}).scalar():
                return True
    return False
