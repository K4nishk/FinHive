"""Q21: the daily call cap holds across two PROCESSES that share the ledger.

The desktop and the API are two processes on one database file. Each reservation takes
the database's own write lock before it counts the day's calls and writes its row, so the
two cannot both take the last call of the day. Two real interpreters race here, as in
`test_spend_cap_two_processes.py`; nothing is mocked.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from sqlalchemy.orm import sessionmaker

APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
CHILD = Path(__file__).with_name("_daily_cap_child.py")
NOON_IST = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)


def _ledger(db: Path) -> SqlAlchemySpendMeter:
    engine = create_sqlite_engine(db)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return SqlAlchemySpendMeter(factory, now=lambda: NOON_IST)


def _race(db: Path, tmp_path: Path, daily_cap: int, processes: int = 2) -> list[dict[str, int]]:
    go = tmp_path / "go"
    children = []
    for n in range(processes):
        ready = tmp_path / f"ready{n}"
        env = {**os.environ, "PYTHONPATH": str(APP_ROOT)}
        children.append(
            (
                ready,
                subprocess.Popen(  # noqa: S603 - our own interpreter and test script
                    [sys.executable, str(CHILD), str(db), str(ready), str(go), str(daily_cap)],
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
        assert proc.returncode == 0, err
        results.append(json.loads(out.strip().splitlines()[-1]))
    return results


def test_two_processes_together_make_exactly_fifty_calls_and_not_one_more(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    meter = _ledger(db)

    results = _race(db, tmp_path, daily_cap=50)

    assert sum(r["errors"] for r in results) == 0  # nobody was turned away by a lock fault
    assert sum(r["monthly"] for r in results) == 0  # the month never came into it
    assert sum(r["granted"] for r in results) == 50
    assert meter.calls_today() == 50


def test_two_processes_on_a_full_day_are_both_refused(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    meter = _ledger(db)
    for n in range(50):
        meter.reserve(f"seed{n}", Decimal("0.0001"), Decimal("5"), daily_cap=50)

    results = _race(db, tmp_path, daily_cap=50)

    assert [r["granted"] for r in results] == [0, 0]
    assert meter.calls_today() == 50
