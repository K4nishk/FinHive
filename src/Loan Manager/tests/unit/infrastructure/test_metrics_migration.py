"""Lane I: Alembic 0003 (metrics tables + reports.owner_edited) is idempotent,
keeps every existing row byte-for-byte, and reverses."""

from __future__ import annotations

from pathlib import Path

import pytest
from loan_manager.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from sqlalchemy import create_engine, inspect

from tests.sqlite_support import committed_connection

LEGACY_REPORTS = (
    "CREATE TABLE reports (id INTEGER PRIMARY KEY, report_id VARCHAR(20) NOT NULL, "
    "report_mode VARCHAR(10), status VARCHAR(10), "
    "actor VARCHAR(5) NOT NULL DEFAULT 'FORM', user_request_ct BLOB, "
    "turn_id VARCHAR(36), created_at DATETIME, updated_at DATETIME)"
)


@pytest.fixture()
def legacy_db(tmp_path: Path) -> Path:
    path = tmp_path / "legacy.db"
    with committed_connection(path) as c:
        c.execute(LEGACY_REPORTS)
        c.execute(
            "INSERT INTO reports (report_id, report_mode, status, actor, user_request_ct) "
            "VALUES ('RPT_1','Create','Approved','AGENT', x'deadbeef')"
        )
        c.commit()
    return path


def _cols(path: Path, table: str) -> list[str]:
    with committed_connection(path) as c:
        return [r[1] for r in c.execute(f"pragma table_info({table})")]


def test_upgrade_adds_column_and_tables_and_keeps_existing_rows(legacy_db) -> None:
    with committed_connection(legacy_db) as c:
        before = c.execute("select * from reports").fetchall()
    engine = create_engine(f"sqlite:///{legacy_db}")
    upgrade_to_head(engine)
    assert "owner_edited" in _cols(legacy_db, "reports")
    assert {"metrics_events", "metrics_daily"} <= set(inspect(engine).get_table_names())
    with committed_connection(legacy_db) as c:
        after = c.execute("select * from reports").fetchall()
    width = len(before[0])  # later migrations add columns after owner_edited (row_version, ...)
    assert [r[:width] for r in after] == before  # old columns identical (incl. the BLOB)
    assert after[0][_cols(legacy_db, "reports").index("owner_edited")] is None  # unknown, not False
    engine.dispose()


def test_upgrade_twice_is_a_no_op(legacy_db) -> None:
    engine = create_engine(f"sqlite:///{legacy_db}")
    upgrade_to_head(engine)
    snapshot = _cols(legacy_db, "reports")
    with committed_connection(legacy_db) as c:  # forget the stamp: every step must check first
        c.execute("DROP TABLE alembic_version")
    upgrade_to_head(engine)
    assert _cols(legacy_db, "reports") == snapshot
    engine.dispose()


def test_upgrade_after_create_all_leaves_a_fresh_ledger_alone(tmp_path) -> None:
    from loan_manager.infrastructure.database.models import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    Base.metadata.create_all(engine)
    upgrade_to_head(engine)
    assert _cols(tmp_path / "fresh.db", "reports").count("owner_edited") == 1
    engine.dispose()


def test_downgrade_removes_only_what_the_migration_added(legacy_db) -> None:
    engine = create_engine(f"sqlite:///{legacy_db}")
    upgrade_to_head(engine)
    downgrade_to(engine, "0002_refresh_tokens")
    assert "owner_edited" not in _cols(legacy_db, "reports")
    names = set(inspect(engine).get_table_names())
    assert "metrics_events" not in names and "metrics_daily" not in names
    with committed_connection(legacy_db) as c:
        assert c.execute("select report_id, user_request_ct from reports").fetchall() == [
            ("RPT_1", b"\xde\xad\xbe\xef")
        ]
    upgrade_to_head(engine)  # and it can go up again
    assert "owner_edited" in _cols(legacy_db, "reports")
    engine.dispose()


def test_a_metrics_events_table_without_its_index_gets_the_index(legacy_db) -> None:
    with committed_connection(legacy_db) as c:
        c.execute(
            "CREATE TABLE metrics_events (id INTEGER PRIMARY KEY, at DATETIME NOT NULL, "
            "kind VARCHAR(16) NOT NULL, name VARCHAR(80) NOT NULL, duration_ms INTEGER NOT NULL, "
            "outcome VARCHAR(32) NOT NULL, error_type VARCHAR(80), steps INTEGER, "
            "prompt_tokens INTEGER, completion_tokens INTEGER, model_calls INTEGER, "
            "cost_usd VARCHAR(24), unpriced_calls INTEGER)"
        )
    engine = create_engine(f"sqlite:///{legacy_db}")
    upgrade_to_head(engine)
    assert "ix_metrics_events_at" in {
        i["name"] for i in inspect(engine).get_indexes("metrics_events")
    }
    engine.dispose()
