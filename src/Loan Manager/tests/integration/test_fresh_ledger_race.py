"""Review N1 (decision Q157): two start-ups on a data folder with no ledger yet.

`DatabaseSession.initialize` ran `create_all` outside the #111 upgrade lock, so two processes
starting together on a fresh folder both created the tables and one failed (`table securities already
exists`, or `database is locked`; 6 of 6 rounds in the review's probe). Now `create_all` takes the
same lock. Two real interpreters race here, as in `test_startup_upgrade_race.py`; nothing is
mocked.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.sqlite_support import committed_connection

APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
CHILD = Path(__file__).with_name("_fresh_ledger_child.py")


@pytest.mark.parametrize("round_", range(3))
def test_two_start_ups_on_a_fresh_data_folder_both_succeed(tmp_path: Path, round_: int) -> None:
    db = tmp_path / "data" / "loans.db"
    go = tmp_path / "go"
    env = {
        **os.environ,
        "PYTHONPATH": str(APP_ROOT),
        "FINHIVE_DATA_DIR": str(tmp_path / "data"),
        "FINHIVE_DB_PATH": str(db),
        "FINHIVE_SPEND_DIR": str(tmp_path / "spend"),
    }
    if "FINHIVE_DATABASE_URL" not in env:  # a Postgres run keeps the key conftest set for it
        env.pop("FINHIVE_KEY_VERSION", None)
    children = []
    for n in range(2):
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
        assert all(proc.poll() is None for _, proc in children), "a child ended early"
        time.sleep(0.005)
    go.write_text("go")
    results = []
    for _, proc in children:
        out, err = proc.communicate(timeout=120)
        assert out.strip(), err[-1500:]
        results.append(json.loads(out.strip().splitlines()[-1]))

    assert results == [{"ok": True}, {"ok": True}]
    with committed_connection(db) as raw:
        assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"securities", "security_history", "reports", "alembic_version"} <= tables
