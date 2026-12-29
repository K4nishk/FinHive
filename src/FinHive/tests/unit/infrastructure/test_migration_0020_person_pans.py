"""Alembic 0020: the PAN tables. The way back refuses while a PAN is held."""

from __future__ import annotations

import pytest
from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from sqlalchemy import inspect, text

pytestmark = pytest.mark.sqlite_only("the migration on a ledger file")
TABLES = {"person_pans", "pan_events"}


def _shape(engine) -> dict:
    found = inspect(engine)
    return {
        t: [(c["name"], str(c["type"]), c["nullable"]) for c in found.get_columns(t)]
        for t in sorted(TABLES)
    }


def test_the_upgrade_makes_what_the_models_say(in_memory_engine):
    from_models = _shape(in_memory_engine)
    upgrade_to_head(in_memory_engine)
    downgrade_to(in_memory_engine, "0019_report_list")
    assert not TABLES & set(inspect(in_memory_engine).get_table_names())
    upgrade_to_head(in_memory_engine)
    assert _shape(in_memory_engine) == from_models
    with in_memory_engine.begin() as c:
        sql = c.execute(text("SELECT sql FROM sqlite_master WHERE name = 'person_pans'")).scalar()
    assert "AUTOINCREMENT" in sql  # a removed person's number is never given to somebody else


def test_the_way_back_refuses_while_a_pan_is_held(in_memory_engine):
    upgrade_to_head(in_memory_engine)
    with in_memory_engine.begin() as c:
        c.execute(text(
            "INSERT INTO person_pans (name_ct, pan_ct, key_version) VALUES (x'00', x'00', 1)"
        ))
    with pytest.raises(RuntimeError, match="holds PANs"):
        downgrade_to(in_memory_engine, "0019_report_list")
