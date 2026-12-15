"""A raw sqlite3 connection for a test that reads or writes a ledger file directly.

Using a sqlite3 connection as a context manager commits or rolls back on exit but never closes the
connection, so Python 3.13 reports `ResourceWarning: unclosed database` when it is collected
(about 730 of them in one full run). `committed_connection` keeps the same commit/rollback and
closes it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


@contextmanager
def committed_connection(database: Any, **kwargs: Any) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(database, **kwargs)
    try:
        with conn:  # commit on success, roll back on an exception
            yield conn
    finally:
        conn.close()
