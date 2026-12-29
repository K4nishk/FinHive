"""Alembic 0019: `reports.list_name`. Old reports are about the securities; the way back refuses to
turn a deposits report into a securities report."""

from __future__ import annotations

import pytest
from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from sqlalchemy import text

pytestmark = pytest.mark.sqlite_only("the migration on a ledger file")

INSERT = (
    "INSERT INTO reports (report_id, report_mode, status, created_at, updated_at, actor{column}) "
    "VALUES (:id, 'Daily', 'Pending', '2026-05-01', '2026-05-01', 'FORM'{value})"
)


def _lists(engine) -> dict:
    with engine.connect() as c:
        return dict(c.execute(text("SELECT report_id, list_name FROM reports")).tuples().all())


def test_an_old_report_becomes_a_securities_report(in_memory_engine):
    upgrade_to_head(in_memory_engine)
    downgrade_to(in_memory_engine, "0018_securities")
    with in_memory_engine.begin() as c:
        assert "list_name" not in {r[1] for r in c.execute(text("PRAGMA table_info(reports)"))}
        c.execute(text(INSERT.format(column="", value="")), {"id": "RPT_20260501_001"})
    upgrade_to_head(in_memory_engine)
    assert _lists(in_memory_engine) == {"RPT_20260501_001": "securities"}
    upgrade_to_head(in_memory_engine)  # again: nothing to do


def test_the_way_back_refuses_while_a_deposits_report_exists(in_memory_engine):
    upgrade_to_head(in_memory_engine)
    with in_memory_engine.begin() as c:
        c.execute(
            text(INSERT.format(column=", list_name", value=", 'deposits'")),
            {"id": "RPT_20260501_001"},
        )
    with pytest.raises(RuntimeError, match="deposits reports"):
        downgrade_to(in_memory_engine, "0018_securities")
    assert _lists(in_memory_engine) == {"RPT_20260501_001": "deposits"}
