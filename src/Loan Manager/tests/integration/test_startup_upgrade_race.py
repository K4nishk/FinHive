"""#111: two copies of the desktop started together both reach the head revision.

Before this lane, both ran `Container.upgrade_ledger()` against one ledger and one of them
failed (10 times out of 10 in the probe that found it). Now one process upgrades while the other
waits on a lock file, then finds the ledger at head and goes on. Two real interpreters race here,
as in the spend-cap proof; nothing is mocked. The ledger starts at 0008, four revisions before
the head (0012).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from loan_manager.infrastructure.alembic_migrations import upgrade_to
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import create_sqlite_engine

from tests.sqlite_support import committed_connection

APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
CHILD = Path(__file__).with_name("_upgrade_race_child.py")
R0008 = "0008_user_preferences"
R0012 = "0012_report_record_original_rates"  # the head: 0008 is four revisions behind it
INDEX = "ix_agent_turns_asked_by_created_at"


def _ledger_at_0008(db: Path, *, break_0009: bool = False) -> None:
    """A ledger four revisions behind the head: made by `create_all`, then the 0009 to 0012
    columns taken away and the stamp set to 0008. With `break_0009`, an object already carries
    the index's name, so 0009 really fails (SQLite shares one namespace for tables and
    indexes)."""
    engine = create_sqlite_engine(db)
    Base.metadata.create_all(engine)
    engine.dispose()
    with committed_connection(db) as raw:
        raw.execute(f"DROP INDEX {INDEX}")
        for column in ("original_interest_rate", "original_commission_rate"):  # 0012 (stack)
            raw.execute(f"ALTER TABLE report_records DROP COLUMN {column}")
        raw.execute("DROP TABLE agent_decision_tally")  # 0011 (lane DEL, N2)
        raw.execute("DROP INDEX ix_reports_expires_at")  # 0011 (lane DEL)
        for column in ("decided_at", "expires_at"):
            raw.execute(f"ALTER TABLE reports DROP COLUMN {column}")
        raw.execute("ALTER TABLE agent_turns DROP COLUMN asked_by")
        for column in ("modified_by", "modified_at", "decided_by"):
            raw.execute(f"ALTER TABLE reports DROP COLUMN {column}")
        for column in ("original_period", "original_unit", "original_tds"):
            raw.execute(f"ALTER TABLE report_records DROP COLUMN {column}")
        if break_0009:
            raw.execute(f"CREATE TABLE {INDEX} (x INTEGER)")
    engine = create_sqlite_engine(db)
    upgrade_to(engine, R0008)
    engine.dispose()


def _revision(db: Path) -> str:
    with committed_connection(db) as raw:
        return raw.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def _columns(db: Path, table: str) -> set[str]:
    with committed_connection(db) as raw:
        return {r[1] for r in raw.execute(f"PRAGMA table_info({table})")}  # noqa: S608 - fixed names


def _race(db: Path, tmp_path: Path, processes: int = 2, **env_extra: str) -> list[tuple[int, dict]]:
    go = tmp_path / "go"
    data = tmp_path / "data"
    env = {**os.environ, "PYTHONPATH": str(APP_ROOT), "FINHIVE_DATA_DIR": str(data), **env_extra}
    env.pop("FINHIVE_DB_PATH", None)
    children = []
    for n in range(processes):
        ready = tmp_path / f"ready{n}"
        children.append(
            (
                ready,
                subprocess.Popen(  # noqa: S603 - our own interpreter and test script
                    [sys.executable, str(CHILD), str(db), str(ready), str(go)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                ),
            )
        )
    deadline = time.time() + 60
    while not all(ready.exists() for ready, _ in children):
        assert time.time() < deadline, "a child never became ready"
        time.sleep(0.01)
    go.write_text("go")
    results = []
    for _, proc in children:
        out, err = proc.communicate(timeout=120)
        assert out.strip(), err  # a child that printed nothing crashed outside the upgrade
        results.append((proc.returncode, json.loads(out.strip().splitlines()[-1])))
    return results


def _backups(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "data" / "backups").glob("*.db"))


@pytest.mark.parametrize("round_", range(3))
def test_two_processes_started_together_both_reach_head(tmp_path: Path, round_: int) -> None:
    db = tmp_path / "ledger.db"
    _ledger_at_0008(db)

    results = _race(db, tmp_path)

    assert results == [(0, {"ok": True}), (0, {"ok": True})]
    assert _revision(db) == R0012
    assert "asked_by" in _columns(db, "agent_turns")
    assert {"modified_by", "modified_at", "decided_by"} <= _columns(db, "reports")
    # one process upgraded and backed up; the other found the ledger at head and did neither
    (copy,) = _backups(tmp_path)
    assert copy.name.startswith("pre-migration-0008-to-0012-")


def test_three_processes_started_together_still_upgrade_once(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    _ledger_at_0008(db)

    results = _race(db, tmp_path, processes=3)

    assert [r for r, _ in results] == [0, 0, 0]
    assert _revision(db) == R0012
    assert len(_backups(tmp_path)) == 1


def test_a_real_upgrade_failure_stops_both_processes(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    _ledger_at_0008(db, break_0009=True)

    results = _race(db, tmp_path)

    assert [code for code, _ in results] == [1, 1]  # neither goes on to serve the ledger
    assert [r["ok"] for _, r in results] == [False, False]
    assert {r["error"] for _, r in results} == {"OperationalError"}  # the type, never the text
    assert _revision(db) == R0008  # the stamp never moved


def test_a_process_that_waits_too_long_refuses_with_a_clear_error(tmp_path: Path) -> None:
    """One process holds the lock (it is 'still upgrading'); the other, with a short wait,
    refuses instead of waiting for ever."""
    from loan_manager.infrastructure.alembic_migrations import ledger_upgrade_lock

    db = tmp_path / "ledger.db"
    _ledger_at_0008(db)
    engine = create_sqlite_engine(db)
    try:
        with ledger_upgrade_lock(engine):  # held by THIS process, for the child's whole run
            results = _race(db, tmp_path, processes=1, FINHIVE_UPGRADE_LOCK_WAIT="0.3")
    finally:
        engine.dispose()

    assert results == [(1, {"ok": False, "error": "LedgerUpgradeBusyError"})]
    assert _revision(db) == R0008
