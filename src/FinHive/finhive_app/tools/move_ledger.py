"""Move a PC ledger to an empty server database: `python -m finhive_app.tools.move_ledger`.

    move_ledger [--map-user <PC user id>=<server user id> ...]            a dry run: counts only
    move_ledger --write --map-user <PC user id>=<server user id> ...      the move

The PC ledger is the SQLite file FinHive opens on this computer (`FINHIVE_DB_PATH`, else the data
folder). It is opened read-only, copied into memory, and never changed. The server is the Postgres
database `FINHIVE_DATABASE_URL` names, under the same TLS rules as the app. It must be at the same
revision and hold no business row. Everything is written, read back and compared in ONE
transaction: either the whole ledger is there or the server database is as it was. The guide is
docs/CLOUD_MIGRATION.md. `move_ledger_tables` says which tables move, and why.

Two key rings, two sets of names:

- `FINHIVE_KEY_VERSION` and `FINHIVE_MASTER_KEY_V<n>` are the SERVER's key, as for every other
  server command.
- The PC's key comes from where FinHive keeps it (the key file or the saved place). A PC key that
  is kept in `.env` is given as `FINHIVE_PC_KEY_VERSION` and `FINHIVE_PC_MASTER_KEY_V<n>`.

The server may not use the PC's key: the command refuses. The address and the server's key are
asked for at a hidden prompt when the environment does not hold them. They are never arguments.

It prints table names, counts, roles and user ids. A name, PAN, amount, email, key, path or address
never reaches its output, and neither does an exception's text.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sqlite3
import sys
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from finhive_app import config

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.engine import Connection, Engine

    from finhive.db.keys import KeyRing
    from finhive_app.tools.move_ledger_tables import Row

NOTHING = "Nothing was written."

BAD_MAP = (
    "--map-user takes <PC user id>=<server user id>. The server user id is the User UID in the "
    f"Supabase dashboard. {NOTHING}"
)
MAP_TWICE = (
    "Each PC user needs a server member of their own: an id is in --map-user twice. Two people "
    f"must not become one in the record of who approved what. {NOTHING}"
)
NO_LEDGER = f"There is no PC ledger here. Set FINHIVE_DB_PATH if it is in another place. {NOTHING}"
NOT_READ = f"The PC ledger could not be read. Restore a backup, or start FinHive once. {NOTHING}"
STILL_OPEN = f"FinHive is open on this PC. Close it, then run this command again. {NOTHING}"
NO_SLOT = f"The data folder of FinHive could not be locked, so FinHive could start. {NOTHING}"
NO_ADDRESS = (
    f"No server database. Set {config.DATABASE_URL_ENV}, or run this command in a terminal and "
    f"type the address. {NOTHING}"
)
SERVER_KEY_NOT_USABLE = (
    "The server's key is not usable. FINHIVE_KEY_VERSION and FINHIVE_MASTER_KEY_V<n> (base64 of "
    f"32 random bytes) must be the ones the online service uses. {NOTHING}"
)
PC_KEY_NOT_USABLE = (
    "The key of the PC ledger is not usable. Plug in the key drive if the key is on one. If the "
    "key is in .env, give it as FINHIVE_PC_KEY_VERSION and FINHIVE_PC_MASTER_KEY_V<n>. "
    f"{NOTHING}"
)
SAME_KEY = (
    "The server's key is also a key of this PC. The server needs a key of its own. Check that "
    "FINHIVE_KEY_VERSION and FINHIVE_MASTER_KEY_V<n> hold the server's key and not the one from "
    f".env. {NOTHING}"
)
PC_NOT_AT_HEAD = (
    "The PC ledger is not up to date. Start this version of FinHive once on the PC, close it, then "
    f"run this command again. {NOTHING}"
)
PC_ROTATION = (
    "A key rotation of the PC ledger is not finished. Start FinHive once on the PC, close it, then "
    f"run this command again. {NOTHING}"
)
PC_UNREADABLE = f"A value of the PC ledger does not open with the PC's key. {NOTHING}"
PC_LOOSE_ROWS = f"The PC ledger holds report rows that belong to no report. {NOTHING}"
UNDECIDED = f"This version has a table that nobody decided how to move. {NOTHING}"
NOT_OPENED = f"The server database could not be opened. {NOTHING}"
SERVER_BUSY = (
    "Another process is using the server database. Stop the online service, then run this command "
    f"again. {NOTHING}"
)
SERVER_NOT_AT_HEAD = (
    "The server database is not up to date. Run python -m finhive_app.tools.upgrade_ledger "
    f"--backup-confirmed on it first. {NOTHING}"
)
SERVER_WITHOUT_RLS = (
    "The server database has a table without row-level security. Run "
    f"python -m finhive_app.tools.check_rls to see which one. {NOTHING}"
)
SERVER_NO_MEMBERS = (
    "The server database has no member yet. Add the owner with "
    f"python -m finhive_app.tools.add_member first. {NOTHING}"
)
SERVER_MANY_ORGS = f"The server database holds more than one organisation. {NOTHING}"
NOT_MAPPED = (
    "Give one --map-user <PC user id>=<server user id> for each person marked NOT MAPPED. "
    f"python -m finhive_app.tools.add_member --list shows the server's members. {NOTHING}"
)
NOT_A_MEMBER = f"A server user id in --map-user is not a member of the server. {NOTHING}"
UNKNOWN_PC_USER = (
    f"A PC user id in --map-user is in none of the records. Check it against the list. {NOTHING}"
)
RECOVERY_WAITING = (
    "Note: an approval was in progress when FinHive last closed on this PC. Check that report "
    "before the real move."
)
LOOK_AGAIN = (
    "Run the dry run again: if it says that the server is not empty, the whole move is there. If "
    "it counts the rows, nothing was written."
)
COMMIT_UNKNOWN = (
    f"The connection broke at the last step, so it is not known if the move was saved. {LOOK_AGAIN}"
)
DRY_RUN_DONE = "Dry run: nothing was written. Add --write to move the ledger."

_PC = "FINHIVE_PC_"
_KEY_NAMES = ("KEY_VERSION", "MASTER_KEY_V")


class Refused(RuntimeError):
    """A fixed sentence for the person at the keyboard."""


@dataclass(frozen=True)
class PcLedger:
    """What is to move: the opened rows of each table and the last number each one gave out."""

    rows_of: dict[str, list[Row]]
    last_numbers: dict[str, int]
    left_behind: dict[str, int]
    people: dict[str, int]
    labels: dict[str, str]
    demo: bool


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m finhive_app.tools.move_ledger",
        description="Move the ledger of this PC to an empty server database.",
    )
    parser.add_argument(
        "--map-user",
        action="append",
        default=[],
        metavar="PC_ID=SERVER_ID",
        help="who a PC user is on the server; repeat it for each person",
    )
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--dry-run", action="store_true", help="count and check only (the default)")
    how.add_argument("--write", action="store_true", help="move the ledger")
    return parser


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    args = _parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    env = dict(os.environ if env is None else env)
    try:
        people = _people_map(args.map_user)
        _run(env, people, write=args.write)
    except Refused as refused:
        print(refused, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - the type only: the text can carry a host or a value
        print(f"The command stopped ({type(exc).__name__}). {LOOK_AGAIN}", file=sys.stderr)
        return 1
    return 0


def _people_map(pairs: Sequence[str]) -> dict[str, str]:
    people: dict[str, str] = {}
    for pair in pairs:
        pc, sep, server = (part.strip() for part in pair.partition("="))
        try:
            server = str(uuid.UUID(server))
        except ValueError:
            raise Refused(BAD_MAP) from None
        if not sep or not pc:
            raise Refused(BAD_MAP)
        if pc in people or server in people.values():
            raise Refused(MAP_TWICE)
        people[pc] = server
    return people


def _run(env: dict[str, str], people: dict[str, str], *, write: bool) -> None:
    from finhive_app.infrastructure import single_instance
    from finhive_app.infrastructure.database.database_url import (
        DatabaseUrlError,
        create_database_engine,
        resolve_database_url,
    )
    from finhive_app.tools.move_ledger_tables import undecided

    if undecided():
        raise Refused(UNDECIDED)
    if not config.DB_PATH.is_file():
        raise Refused(NO_LEDGER)
    _ask_for_what_is_missing(env)
    try:
        url = resolve_database_url(env)
    except DatabaseUrlError as exc:  # a fixed sentence: it never quotes the setting
        raise Refused(f"Cannot open the server database: {exc}. {NOTHING}") from None
    server_ring = _server_ring(env)
    # Held to the end: FinHive cannot start and write a row that would then be left behind.
    try:
        slot = single_instance.claim(config.DATA_DIR)
    except single_instance.AlreadyOpenError:
        raise Refused(STILL_OPEN) from None
    except OSError:
        raise Refused(NO_SLOT) from None
    try:
        pc_ring = _pc_ring(env)
        if set(pc_ring.masters.values()) & set(server_ring.masters.values()):
            raise Refused(SAME_KEY)
        ledger = _read_pc_ledger(pc_ring)
        if config.RECOVERY_FILE.exists():
            print(RECOVERY_WAITING, file=sys.stderr)
        try:
            engine = create_database_engine(url)
        except Exception:  # noqa: BLE001 - the driver's text names the host and the user
            raise Refused(NOT_OPENED) from None
        try:
            _to_server(engine, ledger, people, server_ring, write=write)
        finally:
            engine.dispose()
    finally:
        slot.release()


# ---- the settings ------------------------------------------------------------------------------


def _key_settings(env: Mapping[str, str], prefix: str) -> dict[str, str]:
    """The key variables that start with `prefix`, under the names `load_key_ring` reads."""
    wanted = tuple(prefix + name for name in _KEY_NAMES)
    return {
        "FINHIVE_" + name[len(prefix) :]: value
        for name, value in env.items()
        if name.startswith(wanted) and value.strip()
    }


def _ask_for_what_is_missing(env: dict[str, str]) -> None:
    if not sys.stdin.isatty():
        return
    if config.database_url_setting(env) is None:
        env[config.DATABASE_URL_ENV] = getpass.getpass("Address of the server database (hidden): ")
    if not _key_settings(env, "FINHIVE_"):
        version = input("Key version of the server (FINHIVE_KEY_VERSION): ").strip()
        env["FINHIVE_KEY_VERSION"] = version
        env[f"FINHIVE_MASTER_KEY_V{version}"] = getpass.getpass("Key of the server (hidden): ")


def _server_ring(env: Mapping[str, str]) -> KeyRing:
    from finhive.db.keys import ConfigError, load_key_ring

    if config.database_url_setting(env) is None:
        raise Refused(NO_ADDRESS)
    try:
        return load_key_ring(_key_settings(env, "FINHIVE_"))
    except ConfigError:  # its text names a variable; a fixed sentence says it all
        raise Refused(SERVER_KEY_NOT_USABLE) from None


def _pc_ring(env: Mapping[str, str]) -> KeyRing:
    """The PC's key, only read: nothing is made, moved or restricted here."""
    from finhive_app.infrastructure.security import key_custody, key_rotation
    from finhive_app.infrastructure.security.key_provider import KeyConfigurationError

    given = _key_settings(env, _PC)
    try:
        if given:
            return key_custody.ring_of(given)
        store = key_custody.current_store(config.key_location_file(), config.KEY_FILE)
        ring = key_custody.ring_of(store.read())
    except (KeyConfigurationError, OSError):
        raise Refused(PC_KEY_NOT_USABLE) from None
    if not key_rotation.settled(config.KEY_FILE, ring.current_version):
        raise Refused(PC_ROTATION)
    return ring


# ---- the PC ledger -----------------------------------------------------------------------------


@contextmanager
def _copy_in_memory(path: Path) -> Iterator[Connection]:
    """A consistent copy of the ledger in memory, taken with SQLite's own backup call from a
    read-only connection. The copy is still encrypted, and no file of it is ever made."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as copy:
        try:
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as held:
                held.backup(copy)
            sound = copy.execute("PRAGMA quick_check").fetchone() == ("ok",)
        except sqlite3.Error:
            sound = False
        if not sound:
            raise Refused(NOT_READ)
        engine = create_engine(
            "sqlite://", creator=lambda: copy, poolclass=StaticPool, hide_parameters=True
        )
        with engine.connect() as connection:
            yield connection


def _at_head(connection: Connection) -> bool:
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from finhive_app.infrastructure.alembic_migrations import SCRIPT_LOCATION

    settings = Config()
    settings.set_main_option("script_location", str(SCRIPT_LOCATION))
    head = ScriptDirectory.from_config(settings).get_current_head()
    return MigrationContext.configure(connection).get_current_revision() == head


def _read_pc_ledger(ring: KeyRing) -> PcLedger:
    from sqlalchemy import inspect, text

    from finhive_app.infrastructure.seed.demo_marker import DEMO_MARKER_KEY
    from finhive_app.tools import move_ledger_tables as tables

    keys = tables.Keys.of(ring)
    with _copy_in_memory(config.DB_PATH) as connection:
        if not _at_head(connection):
            raise Refused(PC_NOT_AT_HEAD)
        if connection.execute(text("PRAGMA foreign_key_check")).first() is not None:
            raise Refused(PC_LOOSE_ROWS)
        try:
            rows_of = {n: tables.read(connection, n, keys) for n in tables.moved_in_order()}
        except tables.OtherKeyVersionError:
            raise Refused(PC_ROTATION) from None
        except tables.UnreadableRowError as exc:
            raise Refused(f"{PC_UNREADABLE} Table: {exc.table}.") from None
        there = set(inspect(connection).get_table_names())
        left = {n: tables.count(connection, n) for n in tables.NOT_MOVED if n in there}
        demo = any(r["year_month"] == DEMO_MARKER_KEY for r in rows_of["security_meta"])
        roles = dict(connection.execute(text("SELECT user_id, role FROM memberships")).all())
        people = dict(tables.people_in(rows_of))
        return PcLedger(
            rows_of,
            tables.last_numbers(connection, rows_of),
            left,
            people,
            _labels(people, roles, demo=demo),
            demo,
        )


def _labels(people: Mapping[str, int], roles: Mapping[str, str], *, demo: bool) -> dict[str, str]:
    """`user 2, bookkeeper` for each PC user id: the number that Account settings shows, and the
    role. The accounts file is read for the order of its ids alone."""
    apart = demo and config.DB_PATH.resolve() != config.DEFAULT_DB_PATH.resolve()
    folder = config.DB_PATH.parent if apart else config.DATA_DIR
    try:
        accounts = json.loads((folder / "auth" / "accounts.json").read_text(encoding="utf-8"))
        ids = [account["user_id"] for account in accounts["accounts"]]
    except (OSError, ValueError, KeyError, TypeError):
        ids = []
    numbers = {user_id: number for number, user_id in enumerate(ids, start=1)}
    return {
        who: f"{f'user {numbers[who]}' if who in numbers else 'no account now'}, "
        f"{roles.get(who, 'no role now')}"
        for who in people
    }


# ---- the server --------------------------------------------------------------------------------


def _to_server(
    engine: Engine,
    ledger: PcLedger,
    people: Mapping[str, str],
    ring: KeyRing,
    *,
    write: bool,
) -> None:
    from finhive_app.infrastructure.alembic_migrations import (
        LedgerUpgradeBusyError,
        ledger_upgrade_lock,
    )
    from finhive_app.infrastructure.database.schema import LedgerInPublicSchemaError
    from finhive_app.infrastructure.database.session import is_lock_timeout

    state = "open"  # then "committing", then "done": what a failure means depends on it
    try:
        with (
            ledger_upgrade_lock(engine),
            engine.connect() as connection,
            connection.begin() as transaction,
        ):
            _check_server(engine, connection, write=write)
            _show(ledger, people)
            _check_people(connection, ledger, people)
            if not write:
                transaction.rollback()
                print(DRY_RUN_DONE)
                return
            rows = _write_and_compare(connection, ledger, people, ring)
            state = "committing"
            transaction.commit()
            state = "done"
    except LedgerUpgradeBusyError:
        raise Refused(SERVER_BUSY) from None
    except LedgerInPublicSchemaError as exc:  # a fixed sentence with table names only
        raise Refused(f"Cannot use the server database: {exc}. {NOTHING}") from None
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 - replaced by a fixed sentence and the type
        if state == "committing":
            raise Refused(COMMIT_UNKNOWN) from None
        if state == "open":
            if is_lock_timeout(exc):
                raise Refused(SERVER_BUSY) from None
            kind = type(exc).__name__
            raise Refused(f"The move stopped ({kind}). The server is as it was.") from None
        # "done": only the release of the lock failed, and it ends with the connection
    print(f"Moved and compared: {rows} rows. The PC ledger was not changed.")


def _check_server(engine: Engine, connection: Connection, *, write: bool) -> None:
    from sqlalchemy import text

    from finhive_app.infrastructure.database.row_security import tables_without_rls
    from finhive_app.infrastructure.database.schema import refuse_ledger_in_public
    from finhive_app.tools import move_ledger_tables as tables

    refuse_ledger_in_public(engine)
    if not write:
        connection.execute(text("SET TRANSACTION READ ONLY"))
    if not _at_head(connection):
        raise Refused(SERVER_NOT_AT_HEAD)
    if tables_without_rls(connection):
        raise Refused(SERVER_WITHOUT_RLS)
    if write:
        # Nobody writes a row between the check below and the commit.
        connection.execute(text("SET LOCAL lock_timeout = '10s'"))
        names = ", ".join((*tables.moved_in_order(), "memberships"))
        connection.execute(text(f"LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE"))
    used = [name for name in tables.moved_in_order() if tables.count(connection, name)]
    if used:
        raise Refused(
            f"The server database is not empty: {', '.join(used)}. This command never adds to a "
            f"ledger that is in use. {NOTHING}"
        )


def _show(ledger: PcLedger, people: Mapping[str, str]) -> None:
    kind = "the demo ledger (made-up data)" if ledger.demo else "a real ledger"
    print(f"This PC holds {kind}.\n\nRows that move:")
    for name, rows in ledger.rows_of.items():
        print(f"  {name:<22}{len(rows):>8}")
    print("\nRows that stay on the PC:")
    for name, number in ledger.left_behind.items():
        print(f"  {name:<22}{number:>8}")
    if ledger.people:
        print("\nPeople in these records:")
        for who, number in sorted(ledger.people.items(), key=lambda item: ledger.labels[item[0]]):
            to = f"-> {people[who]}" if who in people else "NOT MAPPED"
            print(f"  {who}  ({ledger.labels[who]}; rows: {number})  {to}")
    print()


def _check_people(connection: Connection, ledger: PcLedger, people: Mapping[str, str]) -> None:
    from sqlalchemy import select

    from finhive_app.infrastructure.auth.models import MembershipModel

    found = connection.execute(select(MembershipModel.user_id, MembershipModel.org_id)).all()
    if not found:
        raise Refused(SERVER_NO_MEMBERS)
    if len({org for _, org in found}) != 1:
        raise Refused(SERVER_MANY_ORGS)
    if people.keys() - ledger.people.keys():
        raise Refused(UNKNOWN_PC_USER)
    if ledger.people.keys() - people.keys():
        raise Refused(NOT_MAPPED)
    # A member who is switched off counts: a person who left can still be the one who approved.
    if set(people.values()) - {user_id for user_id, _ in found}:
        raise Refused(NOT_A_MEMBER)


def _write_and_compare(
    connection: Connection, ledger: PcLedger, people: Mapping[str, str], ring: KeyRing
) -> int:
    from finhive_app.tools import move_ledger_tables as tables

    keys = tables.Keys.of(ring)
    sent = {
        name: tables.with_server_people(name, rows, people)
        for name, rows in ledger.rows_of.items()
    }
    for name, rows in sent.items():
        tables.write(connection, name, rows, keys)
    tables.set_sequences(connection, ledger.last_numbers)
    for name, rows in sent.items():
        try:
            tables.compare(connection, name, rows, keys)
        except (
            tables.DifferentRowError,
            tables.UnreadableRowError,
            tables.OtherKeyVersionError,
        ):
            raise Refused(
                f"The server does not hold what was sent (table {name}). The server is as it was."
            ) from None
        print(f"  {name:<22}{len(rows):>8}  the same")
    return sum(len(rows) for rows in sent.values())


if __name__ == "__main__":
    sys.exit(main())
