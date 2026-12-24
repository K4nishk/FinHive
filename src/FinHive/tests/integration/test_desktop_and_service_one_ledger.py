"""Lane SYNC (decision Q125): the desktop and the web service may run together on one ledger.

Two real interpreters, one ledger file and one data folder, released together from a gate (as
in #111 and the spend-cap proofs); nothing is mocked. Each child runs the code both apps run:
the desktop's start-up steps and use cases, or the service's own start-up.

- Both open the ledger in WAL with a 5 s busy timeout, and securities written by both at the same
  moment all land, each with its own reference id (the busy timeout, the write lock and the
  #83 reference-id retry).
- Starting the service and the desktop together upgrades the ledger once, with one backup (#111).
- Two purges at the same moment delete each expired report exactly once, and no purge fails.
- Two processes backing up at the same moment never copy at the same time, and keep every copy.
The approval recovery file and the spend files are covered in INSIGHTS.md (lane SYNC).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from tests.sqlite_support import committed_connection

from .test_startup_upgrade_race import R0008, _ledger_at_0008, _revision

APP_ROOT = Path(__file__).resolve().parents[2]  # src/FinHive
CHILD = Path(__file__).with_name("_one_ledger_child.py")
UPGRADE_CHILD = Path(__file__).with_name("_upgrade_race_child.py")
HEAD = "0022_membership_sign_in"


def _env(tmp_path: Path, db: Path) -> dict[str, str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(APP_ROOT),
        "FINHIVE_DATA_DIR": str(tmp_path / "data"),
        "FINHIVE_DB_PATH": str(db),
        "FINHIVE_SPEND_DIR": str(tmp_path / "spend"),
    }
    if "FINHIVE_DATABASE_URL" not in env:  # a Postgres run keeps the key conftest set for it
        env.pop("FINHIVE_KEY_VERSION", None)
    return env


def _result(out: str) -> dict:
    lines = [line for line in out.splitlines() if line.startswith("RESULT ")]
    return json.loads(lines[-1][len("RESULT "):]) if lines else {"ok": False, "error": "no result"}


def _once(tmp_path: Path, db: Path, mode: str, count: int = 0) -> dict:
    done = subprocess.run(  # noqa: S603 - our own interpreter and test script
        [sys.executable, str(CHILD), mode, str(db), str(tmp_path / "-"), str(tmp_path / "-"),
         str(count)],
        env=_env(tmp_path, db),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return _result(done.stdout)


def _race(tmp_path: Path, db: Path, commands: list[list[str]]) -> list[dict]:
    """Start one process per command, wait until each is at its gate, open it, collect."""
    go = tmp_path / f"go-{time.monotonic_ns()}"
    children = []
    for n, command in enumerate(commands):
        ready = tmp_path / f"ready-{go.name}-{n}"
        argv = [sys.executable, *[a.replace("{ready}", str(ready)).replace("{go}", str(go))
                                  for a in command]]
        child = subprocess.Popen(  # noqa: S603 - our own interpreter and test scripts
            argv, env=_env(tmp_path, db), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        )
        children.append((ready, child))
    deadline = time.monotonic() + 60
    while not all(ready.exists() for ready, _ in children):
        assert time.monotonic() < deadline, "a process never reached the gate"
        assert all(child.poll() is None for _, child in children), "a process ended early"
        time.sleep(0.01)
    go.write_text("go")
    results = []
    for _, child in children:
        out, _err = child.communicate(timeout=120)
        results.append((child.returncode, _result(out) if "RESULT " in out else json.loads(
            out.strip().splitlines()[-1])))
    return [{"code": code, **result} for code, result in results]


def _child(mode: str, db: Path, count: int = 0) -> list[str]:
    return [str(CHILD), mode, str(db), "{ready}", "{go}", str(count)]


def _count(db: Path, sql: str) -> int:
    with committed_connection(db) as raw:
        return raw.execute(sql).fetchone()[0]


# ---- writes from both at once ----------------------------------------------------------------


def test_both_processes_run_wal_with_a_busy_timeout_and_every_security_written_at_once_lands(
    tmp_path,
):
    db = tmp_path / "data" / "finhive.db"
    _once(tmp_path, db, "key")

    desktop, service = _race(tmp_path, db, [_child("write", db, 25), _child("write", db, 25)])

    for result in (desktop, service):
        assert (result["code"], result["ok"]) == (0, True), result
        assert (result["journal_mode"], result["busy_timeout"]) == ("wal", 5000)
    made = desktop["created"] + service["created"]
    assert len(made) == len(set(made)) == 50  # every security, each with its own reference id
    assert _count(db, "SELECT count(*) FROM securities") == 50
    assert _count(db, "PRAGMA integrity_check") == "ok"


# ---- the migration ---------------------------------------------------------------------------


def test_the_service_and_the_desktop_starting_together_upgrade_the_ledger_once(tmp_path):
    for round_ in range(3):  # a race: one round can pass by luck
        folder = tmp_path / f"round{round_}"
        folder.mkdir()
        db = folder / "data" / "finhive.db"
        db.parent.mkdir()
        _ledger_at_0008(db)
        assert _revision(db) == R0008
        _once(folder, db, "key")

        service, desktop = _race(
            folder,
            db,
            [_child("service", db), [str(UPGRADE_CHILD), str(db), "{ready}", "{go}"]],
        )

        assert (service["code"], service["ok"]) == (0, True), (round_, service)
        assert (desktop["code"], desktop["ok"]) == (0, True), (round_, desktop)
        assert _revision(db) == HEAD
        backups = sorted((folder / "data" / "backups").glob("pre-migration-*"))
        assert [b.name.split("-")[2:5] for b in backups] == [["0008", "to", "0022"]]  # one


# ---- the purge -------------------------------------------------------------------------------


def test_two_purges_at_the_same_moment_delete_each_expired_report_exactly_once(tmp_path):
    db = tmp_path / "data" / "finhive.db"
    _once(tmp_path, db, "seed-expired", 12)

    first, second = _race(tmp_path, db, [_child("purge", db), _child("purge", db)])

    for result in (first, second):
        assert (result["code"], result["ok"]) == (0, True), result
    deleted = first["deleted"] + second["deleted"]
    assert sorted(deleted) == [f"RPT_20260501_{n:03d}" for n in range(1, 13)]  # each once
    assert not set(first["deleted"]) & set(second["deleted"])
    remaining = {"RPT_20260501_901", "RPT_20260501_902"}
    with committed_connection(db) as raw:
        assert {r[0] for r in raw.execute("SELECT report_id FROM reports")} == remaining


# ---- backups ---------------------------------------------------------------------------------


def test_two_processes_backing_up_at_once_never_copy_together_and_keep_every_copy(tmp_path):
    db = tmp_path / "data" / "finhive.db"
    _once(tmp_path, db, "key")

    first, second = _race(tmp_path, db, [_child("backup", db, 3), _child("backup", db, 3)])

    for result in (first, second):
        assert (result["code"], result["ok"]) == (0, True), result
    copies = sorted(first["copies"] + second["copies"])
    overlaps = [(a, b) for a, b in zip(copies, copies[1:], strict=False) if b[0] < a[1]]
    assert overlaps == []  # one copy at a time, across both processes
    files = first["files"] + second["files"]
    assert len(set(files)) == 6  # none overwrote another made in the same second
    for name in files:
        with committed_connection(tmp_path / "data" / "backups" / name) as copy:
            assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
