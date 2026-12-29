"""Alembic 0024 (Q246, Q247): the two tables, on a ledger from before and on one that has them."""

from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from sqlalchemy import inspect

TABLES = {"security_events", "app_secrets"}
SIZES = {"value_size", "heading_size"}


def _preferences(engine) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns("user_preferences")}


def test_0024_adds_both_tables_and_takes_them_away(in_memory_engine):
    upgrade_to_head(in_memory_engine)
    downgrade_to(in_memory_engine, "0023_report_setups")
    assert not TABLES & set(inspect(in_memory_engine).get_table_names())
    assert not SIZES & _preferences(in_memory_engine)
    upgrade_to_head(in_memory_engine)
    upgrade_to_head(in_memory_engine)
    assert SIZES <= _preferences(in_memory_engine)
    assert TABLES <= set(inspect(in_memory_engine).get_table_names())
