"""#85, LLM06: the monthly cap holds across two PROCESSES that share the ledger.

The desktop and the API are two processes on one database file. A lock in one
process's memory cannot hold the other back, so each takes the database's own
write lock before it reads the month and writes its reservation. Two real
interpreters race here, as in lane E's refresh-token proof; nothing is mocked.

The probe that found this took $4.90 of a $5 cap to $5.90 with two turns at once.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

from loan_manager.infrastructure.database.models import Base, SpendBase
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from sqlalchemy.orm import sessionmaker

APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
CHILD = Path(__file__).with_name("_spend_cap_child.py")
CAP = Decimal("5")


def _seed(db: Path, spent: str) -> SqlAlchemySpendMeter:
    engine = create_sqlite_engine(db)
    Base.metadata.create_all(engine)
    SpendBase.metadata.create_all(engine)  # the spend file's table (Q38)
    meter = SqlAlchemySpendMeter(sessionmaker(bind=engine, expire_on_commit=False))
    meter.settle(meter.reserve("seed", Decimal(spent), CAP), Decimal(spent))
    return meter


def _race(db: Path, tmp_path: Path, processes: int = 2) -> list[dict[str, int]]:
    go = tmp_path / "go"
    children = []
    for n in range(processes):
        ready = tmp_path / f"ready{n}"
        env = {**os.environ, "PYTHONPATH": str(APP_ROOT)}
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
        assert proc.returncode == 0, err
        results.append(json.loads(out.strip().splitlines()[-1]))
    return results


def test_two_processes_cannot_spend_the_same_headroom(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    meter = _seed(db, "4.90")  # 0.10 of headroom: ten reservations of 0.01 in all

    results = _race(db, tmp_path)

    granted = sum(r["granted"] for r in results)
    assert sum(r["errors"] for r in results) == 0  # nobody was turned away by a lock fault
    assert granted == 10  # every cent of headroom used, and none twice
    assert meter.month_to_date_usd() == Decimal("5.00")
    assert meter.month_to_date_usd() <= CAP


def test_two_processes_with_no_headroom_are_both_refused(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    meter = _seed(db, "5.00")

    results = _race(db, tmp_path)

    assert [r["granted"] for r in results] == [0, 0]
    assert meter.month_to_date_usd() == CAP
