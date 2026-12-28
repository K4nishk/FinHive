"""Alembic 0023: the saved report setups (Q239)."""

from __future__ import annotations

import pytest
from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from sqlalchemy import inspect

pytestmark = pytest.mark.sqlite_only("the migration on a ledger file")


def _shape(engine) -> list:
    columns = inspect(engine).get_columns("report_setups")
    return [(c["name"], str(c["type"]), c["nullable"]) for c in columns]


def test_the_upgrade_makes_what_the_model_says_and_the_way_back_drops_it(in_memory_engine):
    from_model = _shape(in_memory_engine)
    upgrade_to_head(in_memory_engine)
    downgrade_to(in_memory_engine, "0022_membership_sign_in")
    assert "report_setups" not in inspect(in_memory_engine).get_table_names()
    upgrade_to_head(in_memory_engine)
    assert _shape(in_memory_engine) == from_model
