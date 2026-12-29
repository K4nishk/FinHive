"""What `move_ledger` does with each table, and how one row is opened, sealed and compared.

Every table of a FinHive ledger is in `MOVED` or in `NOT_MOVED`, with the reason. A new table that
is in neither stops the command (`undecided`), and a test fails before that. A column that names a
person is in `USER_COLUMNS`: the accounts of a PC do not exist on the server.

Rows are read and written through SQLAlchemy Core with the encrypted columns as plain bytes, as
`key_rotation.reencrypt` does. So the two key rings are always named, and the ORM's own hooks
(which raise `row_version` and use the one active ring) never run.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import JSON, Integer, LargeBinary, column, func, insert, select, table, text
from sqlalchemy.engine import Connection

import finhive_app.infrastructure.auth.models  # noqa: F401 - registers its tables on Base
from finhive.db.blind_index import compute_blind_index
from finhive.db.encryption import DecryptionError, decrypt_field, encrypt_field
from finhive.db.keys import KeyRing
from finhive_app.infrastructure.database.models import Base, HostedBase, SpendBase

MOVED: dict[str, str] = {
    "securities": "the Securities list",
    "deposits": "the Deposits list",
    "security_history": "the closed securities",
    "security_meta": "the last reference number of each month, so that no number is used twice",
    "deposit_meta": "the same for the Deposits list",
    "reports": "the reports, with who changed and who approved each one",
    "report_records": "the rows of the reports",
    "report_meta": "the last report number of each day",
    "report_setups": "the saved report setups",
    "agent_turns": "the questions to Ask FinHive: a report names the question that made it",
    "agent_decision_tally": "the counts of deleted Ask FinHive reports, for the approval rate",
    "person_pans": "the people and their PAN",
    "pan_events": "the record of each PAN added, changed, shown or removed",
    "user_preferences": "the theme and the colours of each person",
}

NOT_MOVED: dict[str, str] = {
    "memberships": "the server has its own members and roles",
    "security_events": "the sign-ins and locks of the PC: the server keeps its own record",
    "app_secrets": "the AI key of the PC: the server has its own, in its secret store",
    "refresh_tokens": "a session of the PC must not work on the server",
    "metrics_events": "timings and model costs of the PC, not business records",
    "metrics_daily": "the daily totals of the same timings and costs",
    "spend_ledger": "spend data: the server counts its own",
    "ask_usage": "spend data: the server counts its own",
    "hosted_key_state": "the dates of the server's own key",
}

# Each column that holds the id of a person.
USER_COLUMNS: dict[str, tuple[str, ...]] = {
    "reports": ("modified_by", "decided_by"),
    "agent_turns": ("asked_by",),
    "pan_events": ("user_id",),
    "user_preferences": ("user_id",),
}
# `agent_turns` keeps a second copy of `asked_by` inside its encrypted trace, and the feedback
# store reads that copy to decide whose question it is.
_TRACE = ("agent_turns", "react_trace_ct")

_CHUNK = 500

Row = dict[str, Any]


class UnreadableRowError(RuntimeError):
    """A value does not open with the key it should be under. Names the table, never the value."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.table = name


class OtherKeyVersionError(RuntimeError):
    """A row is stamped with a key version that is not the current one: a rotation is unfinished."""


class DifferentRowError(RuntimeError):
    """What the server holds is not what was sent. Names the table, never the value."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.table = name


@dataclass(frozen=True)
class Keys:
    """The current key of one ring, derived once."""

    version: int
    data: bytes
    index: bytes

    @classmethod
    def of(cls, ring: KeyRing) -> Keys:
        return cls(ring.current_version, ring.key_data(), ring.key_index())


def known_tables() -> set[str]:
    return {t.name for base in (Base, HostedBase, SpendBase) for t in base.metadata.sorted_tables}


def undecided() -> set[str]:
    """The tables FinHive has and nobody decided about. Empty, or the command does not run."""
    return known_tables() ^ (MOVED.keys() | NOT_MOVED.keys())


def moved_in_order() -> list[str]:
    """The tables to move, each one after the tables it points at."""
    return [t.name for t in Base.metadata.sorted_tables if t.name in MOVED]


def _source_of(name: str):
    """The table with its encrypted columns and blind indexes as plain bytes."""

    def kind(c):
        if c.name.endswith(("_ct", "_bidx")):
            return LargeBinary()
        # The app reads an SQL NULL and a JSON null alike. NULL is what it writes for "not set".
        return JSON(none_as_null=True) if isinstance(c.type, JSON) else c.type

    return table(name, *(column(c.name, kind(c)) for c in Base.metadata.tables[name].columns))


def _key_columns(name: str) -> list[str]:
    return [c.name for c in Base.metadata.tables[name].primary_key.columns]


def _is_made_by_the_key(column_name: str) -> bool:
    return column_name.endswith("_bidx") or column_name == "key_version"


def count(connection: Connection, name: str) -> int:
    return connection.scalar(select(func.count()).select_from(table(name))) or 0


def read(connection: Connection, name: str, keys: Keys, *, check_index: bool = False) -> list[Row]:
    """Every row of `name` in the order of its key, opened: a `_ct` column holds its text. The
    blind indexes and `key_version` are left out, because they belong to the key and not to the
    record. `check_index` compares them with what `keys` gives (the server's rows)."""
    t = _source_of(name)
    out = []
    for stored in connection.execute(select(t).order_by(*(t.c[k] for k in _key_columns(name)))):
        cells = dict(stored._mapping)
        stamp = cells.get("key_version")
        if stamp is not None and stamp != keys.version:
            raise OtherKeyVersionError
        opened: Row = {}
        for key, value in cells.items():
            if _is_made_by_the_key(key):
                continue
            if key.endswith("_ct") and value is not None:
                try:
                    value = decrypt_field(bytes(value), keys.data)
                except (DecryptionError, UnicodeDecodeError, ValueError):
                    raise UnreadableRowError(name) from None
            opened[key] = value
        if check_index:
            wanted = _made_by_the_key(name, opened, keys)
            if any(_bytes(cells[key]) != value for key, value in wanted.items()):
                raise DifferentRowError(name)
        out.append(opened)
    return out


def _bytes(value: Any) -> Any:
    return bytes(value) if isinstance(value, memoryview) else value


def _made_by_the_key(name: str, opened: Row, keys: Keys) -> Row:
    """The blind indexes and `key_version` of an opened row under `keys`."""
    out: Row = {}
    for c in Base.metadata.tables[name].columns:
        if c.name.endswith("_bidx"):
            base = c.name[: -len("_bidx")]
            plain = opened[f"{base}_ct"]
            out[c.name] = (
                None if plain is None else compute_blind_index(plain, keys.index, column=base)
            )
        elif c.name == "key_version":
            sealed = any(v is not None for k, v in opened.items() if k.endswith("_ct"))
            out[c.name] = keys.version if sealed or not c.nullable else None
    return out


def write(connection: Connection, name: str, rows: list[Row], keys: Keys) -> None:
    """Insert opened rows, sealed under `keys`. Ids and version numbers are written as they are."""
    t = _source_of(name)
    for start in range(0, len(rows), _CHUNK):
        sealed = []
        for opened in rows[start : start + _CHUNK]:
            row = {
                k: encrypt_field(v, keys.data) if k.endswith("_ct") and v is not None else v
                for k, v in opened.items()
            }
            sealed.append({**row, **_made_by_the_key(name, opened, keys)})
        connection.execute(insert(t), sealed)


def compare(connection: Connection, name: str, sent: list[Row], keys: Keys) -> None:
    """Read `name` back from the server and compare it with what was sent, value by value."""
    if count(connection, name) != len(sent):
        raise DifferentRowError(name)
    held = read(connection, name, keys, check_index=True)
    by_key = _by_key(name, held)
    wanted = _by_key(name, sent)
    if by_key != wanted or len(wanted) != len(sent):
        raise DifferentRowError(name)


def _by_key(name: str, rows: list[Row]) -> dict[tuple, Row]:
    keys = _key_columns(name)
    return {tuple(row[k] for k in keys): row for row in rows}


# ---- people ------------------------------------------------------------------------------------


def _trace_of(name: str, row: Row) -> dict | None:
    """The opened trace, when it names who asked."""
    if name != _TRACE[0] or row[_TRACE[1]] is None:
        return None
    trace = json.loads(row[_TRACE[1]])
    return trace if isinstance(trace, dict) and trace.get("asked_by") else None


def people_in(rows_of: Mapping[str, list[Row]]) -> Counter[str]:
    """Each user id the rows name, with the number of rows that name it."""
    found: Counter[str] = Counter()
    for name, rows in rows_of.items():
        for row in rows:
            named = {row[c] for c in USER_COLUMNS.get(name, ()) if row[c] is not None}
            trace = _trace_of(name, row)
            if trace is not None:
                named.add(trace["asked_by"])
            found.update(named)
    return found


def with_server_people(name: str, rows: Iterable[Row], people: Mapping[str, str]) -> list[Row]:
    """The rows with each PC user id replaced by the server member it maps to."""
    out = []
    for row in rows:
        changed = dict(row)
        for c in USER_COLUMNS.get(name, ()):
            if row[c] is not None:
                changed[c] = people[row[c]]
        trace = _trace_of(name, row)
        if trace is not None:
            trace["asked_by"] = people[trace["asked_by"]]
            # As `encrypt_json` writes it, so the text stays the same but for the id.
            changed[_TRACE[1]] = json.dumps(trace, separators=(",", ":"), sort_keys=True)
        out.append(changed)
    return out


# ---- numbers -----------------------------------------------------------------------------------


def numbered_tables() -> list[str]:
    """The moved tables whose `id` the database gives out."""
    return [
        name
        for name in moved_in_order()
        if (c := Base.metadata.tables[name].autoincrement_column) is not None
        and isinstance(c.type, Integer)
    ]


def last_numbers(connection: Connection, rows_of: Mapping[str, list[Row]]) -> dict[str, int]:
    """The last `id` each numbered table gave out on the PC. For `person_pans` that can be higher
    than any row: the number of a removed person is never used again, because `pan_events` still
    names it. SQLite keeps it in `sqlite_sequence`."""
    last = {name: max((r["id"] for r in rows_of[name]), default=0) for name in numbered_tables()}
    used = max((r["person_id"] for r in rows_of["pan_events"]), default=0)
    last["person_pans"] = max(last["person_pans"], used)
    if connection.scalar(text("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'")):
        for name, number in connection.execute(text("SELECT name, seq FROM sqlite_sequence")):
            if name in last:
                last[name] = max(last[name], int(number))
    return last


def set_sequences(connection: Connection, last: Mapping[str, int]) -> None:
    """The next new row gets the number after the last one. `ALTER SEQUENCE` and not `setval`:
    it is part of the transaction, so a move that fails leaves the numbers alone too."""
    for name, number in last.items():
        sequence = connection.scalar(
            select(func.pg_get_serial_sequence(name, "id"))
        )
        if sequence is None:
            raise DifferentRowError(name)
        connection.execute(text(f"ALTER SEQUENCE {sequence} RESTART WITH {int(number) + 1}"))
