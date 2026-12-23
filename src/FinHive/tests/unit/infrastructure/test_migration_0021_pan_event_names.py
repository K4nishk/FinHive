"""Alembic 0021: the name on a PAN record, encrypted (Q227)."""

from __future__ import annotations

import pytest
from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from sqlalchemy import inspect, text

pytestmark = pytest.mark.sqlite_only("the migration on a ledger file")


def _columns(engine) -> list[str]:
    return [c["name"] for c in inspect(engine).get_columns("pan_events")]


def test_an_old_record_is_kept_both_ways_and_the_upgrade_can_run_twice(in_memory_engine):
    upgrade_to_head(in_memory_engine)
    downgrade_to(in_memory_engine, "0020_person_pans")
    assert not {"name_ct", "key_version"} & set(_columns(in_memory_engine))
    with in_memory_engine.begin() as c:
        c.execute(text(
            "INSERT INTO pan_events (at, person_id, action, user_id) "
            "VALUES ('2026-01-01 00:00:00', 1, 'added', 'u')"
        ))
    upgrade_to_head(in_memory_engine)
    upgrade_to_head(in_memory_engine)
    assert _columns(in_memory_engine)[-2:] == ["name_ct", "key_version"]
    with in_memory_engine.begin() as c:
        assert c.execute(text("SELECT name_ct, key_version FROM pan_events")).one() == (None, None)
