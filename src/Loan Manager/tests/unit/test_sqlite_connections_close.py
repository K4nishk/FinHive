"""A test that opens a ledger file with sqlite3 closes the connection (3.13 debt, lane DEBT).

`with sqlite3.connect(...) as conn:` does not close, so the suite emitted about 730
`ResourceWarning: unclosed database` on Python 3.13. The helper closes, and a scan keeps the old
form out of the tests.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from tests.sqlite_support import committed_connection

pytestmark = pytest.mark.sqlite_only("it checks raw sqlite3 connections in the tests")

TESTS = Path(__file__).resolve().parents[1]
OLD_FORM = re.compile(r"\bwith\s+sqlite3\.connect\(")


def test_the_connection_is_closed_on_exit(tmp_path: Path) -> None:
    with committed_connection(tmp_path / "a.db") as conn:
        conn.execute("create table t (x integer)")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("select 1")


def test_a_write_is_committed_on_exit(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    with committed_connection(path) as conn:
        conn.execute("create table t (x integer)")
        conn.execute("insert into t values (7)")
    reader = sqlite3.connect(path)
    try:
        assert reader.execute("select x from t").fetchall() == [(7,)]
    finally:
        reader.close()


def test_an_exception_rolls_back_and_still_closes(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    with committed_connection(path) as conn:
        conn.execute("create table t (x integer)")
    with pytest.raises(RuntimeError), committed_connection(path) as conn:
        conn.execute("insert into t values (1)")
        raise RuntimeError("stop")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("select 1")
    reader = sqlite3.connect(path)
    try:
        assert reader.execute("select count(*) from t").fetchone() == (0,)
    finally:
        reader.close()


def test_no_test_uses_with_sqlite3_connect() -> None:
    here = Path(__file__).resolve()
    offenders = [
        f"{path.relative_to(TESTS)}:{number}"
        for path in sorted(TESTS.rglob("*.py"))
        if path.resolve() != here
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if OLD_FORM.search(line)
    ]
    advice = "use tests.sqlite_support.committed_connection (it closes): "
    assert offenders == [], advice + ", ".join(offenders)
