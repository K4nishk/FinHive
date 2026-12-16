"""#85: Alembic 0004 adds `agent_turns.partly_unpriced` and the `spend_ledger`
table. Idempotent, keeps every existing row byte for byte, and reverses."""
from __future__ import annotations

from pathlib import Path

import pytest
from loan_manager.infrastructure.alembic_migrations import downgrade_to, upgrade_to
from loan_manager.infrastructure.database.models import Base
from sqlalchemy import create_engine, inspect

from tests.sqlite_support import committed_connection

# This module tests 0004 itself. Alembic 0007 (wave 3) drops the table 0004 makes, so the
# head no longer has it: every upgrade here stops at 0004.
REV_0004 = "0004_spend_ledger_and_unpriced_flag"

LEGACY_AGENT_TURNS = (
    "CREATE TABLE agent_turns (id VARCHAR(36) PRIMARY KEY, conversation_id VARCHAR(36) NOT NULL, "
    "user_message_ct BLOB NOT NULL, react_trace_ct BLOB NOT NULL, prompt_tokens INTEGER, "
    "completion_tokens INTEGER, cost_usd VARCHAR(24), latency_ms INTEGER NOT NULL, "
    "model VARCHAR(128), feedback VARCHAR(4), key_version SMALLINT NOT NULL, "
    "created_at DATETIME NOT NULL, prompt_version VARCHAR(64) NOT NULL, "
    "outcome VARCHAR(32) NOT NULL, step_count INTEGER NOT NULL, finish_reason VARCHAR(32), "
    "eval_scores_ct BLOB)"
)


@pytest.fixture()
def legacy_db(tmp_path: Path) -> Path:
    path = tmp_path / "legacy.db"
    with committed_connection(path) as c:
        c.execute(LEGACY_AGENT_TURNS)
        c.execute(
            "INSERT INTO agent_turns VALUES ('t1', 'c1', x'0102', x'0304', 5, 6, NULL, 7, 'm', "
            "NULL, 1, '2026-12-01 10:00:00', 'pv', 'answered', 2, 'stop', NULL)"
        )
        c.commit()
    return path


def _cols(path: Path, table: str) -> list[str]:
    with committed_connection(path) as c:
        return [r[1] for r in c.execute(f"pragma table_info({table})")]


def test_upgrade_adds_the_flag_and_the_ledger_and_keeps_every_existing_row(legacy_db) -> None:
    with committed_connection(legacy_db) as c:
        before = c.execute("select * from agent_turns").fetchall()
    engine = create_engine(f"sqlite:///{legacy_db}")

    upgrade_to(engine, REV_0004)

    assert "partly_unpriced" in _cols(legacy_db, "agent_turns")
    assert "spend_ledger" in inspect(engine).get_table_names()
    with committed_connection(legacy_db) as c:
        after = c.execute("select * from agent_turns").fetchall()
    assert [r[:-1] for r in after] == before  # old columns identical, BLOBs included
    assert after[0][-1] is None  # unknown, never False, for a turn that predates the flag
    engine.dispose()


def test_the_ledger_table_has_the_columns_and_indexes_the_meter_reads(legacy_db) -> None:
    engine = create_engine(f"sqlite:///{legacy_db}")
    upgrade_to(engine, REV_0004)

    assert _cols(legacy_db, "spend_ledger") == [
        "id", "turn_id", "created_at", "reserved_usd", "settled_usd",
    ]
    indexed = {i["name"] for i in inspect(engine).get_indexes("spend_ledger")}
    assert {"ix_spend_ledger_turn_id", "ix_spend_ledger_created_at"} <= indexed
    engine.dispose()


def test_upgrade_twice_is_a_no_op(legacy_db) -> None:
    engine = create_engine(f"sqlite:///{legacy_db}")
    upgrade_to(engine, REV_0004)
    snapshot = _cols(legacy_db, "agent_turns")
    with committed_connection(legacy_db) as c:  # forget the stamp: every step must check first
        c.execute("DROP TABLE alembic_version")

    upgrade_to(engine, REV_0004)

    assert _cols(legacy_db, "agent_turns") == snapshot
    assert _cols(legacy_db, "agent_turns").count("partly_unpriced") == 1
    engine.dispose()


def test_upgrade_after_create_all_leaves_a_fresh_ledger_alone(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    Base.metadata.create_all(engine)  # a ledger the demo seed or a test made

    upgrade_to(engine, REV_0004)

    assert _cols(tmp_path / "fresh.db", "agent_turns").count("partly_unpriced") == 1
    engine.dispose()


def test_a_table_made_without_its_indexes_gets_them(legacy_db) -> None:
    with committed_connection(legacy_db) as c:
        c.execute(
            "CREATE TABLE spend_ledger (id VARCHAR(32) PRIMARY KEY, turn_id VARCHAR(36) NOT NULL, "
            "created_at DATETIME NOT NULL, reserved_usd VARCHAR(24) NOT NULL, "
            "settled_usd VARCHAR(24))"
        )
    engine = create_engine(f"sqlite:///{legacy_db}")

    upgrade_to(engine, REV_0004)

    indexed = {i["name"] for i in inspect(engine).get_indexes("spend_ledger")}
    assert "ix_spend_ledger_turn_id" in indexed
    engine.dispose()


def test_downgrade_removes_only_what_the_migration_added(legacy_db) -> None:
    engine = create_engine(f"sqlite:///{legacy_db}")
    upgrade_to(engine, REV_0004)

    downgrade_to(engine, "0003_metrics_and_owner_edits")

    assert "partly_unpriced" not in _cols(legacy_db, "agent_turns")
    assert "spend_ledger" not in inspect(engine).get_table_names()
    with committed_connection(legacy_db) as c:
        assert c.execute("select id, user_message_ct, cost_usd from agent_turns").fetchall() == [
            ("t1", b"\x01\x02", None)
        ]
    upgrade_to(engine, REV_0004)  # and it can go up again
    assert "partly_unpriced" in _cols(legacy_db, "agent_turns")
    engine.dispose()


def test_a_ledger_with_no_agent_turns_table_upgrades_and_downgrades(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")

    upgrade_to(engine, REV_0004)
    assert "spend_ledger" in inspect(engine).get_table_names()
    downgrade_to(engine, "0003_metrics_and_owner_edits")

    assert "spend_ledger" not in inspect(engine).get_table_names()
    engine.dispose()
