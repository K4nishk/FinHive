"""Rotating the master encryption key (lane W-ACCT; Q139 to Q143, Q146, Q147, Q149, Q151).

A rotation, in order:

1. Refuse a key that comes from the environment (`.env`, `setx`): the app did not make it and
   cannot change where it is kept, so the owner rotates it by hand (banner "Your key is set in
   .env"). Refuse while another FinHive process is open (the single-instance slots, Q160), so no
   process keeps writing with the old ring.
2. Under the #111 ledger upgrade lock: back the ledger up. A failed backup stops here.
3. Add a new master to the key file and make it the current version. The OLD masters stay in
   the file: every backup made before (including the one from step 2) is encrypted with them,
   and a restored backup must still open. What rotation buys is that a key that leaked (an old
   copy of the file, an exported `.env`) no longer reads the ledger as it is from now on.
4. Make the new ring the active one, so a write that lands meanwhile uses the new key.
5. Re-encrypt every `*_ct` cell, recompute every `*_bidx` blind index and set `key_version`,
   in ONE transaction that holds SQLite's write lock from its start (`SQLITE_WRITE_LOCK`).
   Tables and columns are found by reflection, so a new encrypted column is covered without a
   change here.
6. Record the rotation in `rotation.json` beside the key file, then rotate the web sign-in key
   (every web session ends; the caller passes that step as `after`).

A rotation cut off after step 3 leaves a ledger the new key file still reads in full (the old
master is loaded too), and the next start finishes it (`at_start_up`): `rotation.json` says
which version was last fully re-encrypted.

`at_start_up` also rotates when 90 days have passed since the last rotation, or since the first
start of this version when there has been none (Q147: the desktop too, with no new screen).
It never raises: a rotation that cannot run is logged and the app starts.

Log lines carry fixed words and version numbers only: never a key, a path or a ledger value.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from base64 import b64encode
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import LargeBinary, column, inspect, select, table, update
from sqlalchemy.engine import Engine

from finhive.db.blind_index import compute_blind_index
from finhive.db.encryption import DecryptionError, decrypt_field, encrypt_field
from finhive.db.keys import KeyRing
from finhive_app.infrastructure.alembic_migrations import ledger_upgrade_lock
from finhive_app.infrastructure.database.session import SQLITE_WRITE_LOCK
from finhive_app.infrastructure.security import hosted_key_state, key_custody, key_log
from finhive_app.infrastructure.security.hosted_key_state import HostedKeyState
from finhive_app.infrastructure.security.key_provider import key_source, load_keys
from finhive_app.infrastructure.security.key_store import KeyStore, KeyStoreError, LocalKeyFile

logger = logging.getLogger(__name__)

ROTATE_EVERY_DAYS = 90
WARN_DAYS_BEFORE = 14
STATE_FILE = "rotation.json"
ENVIRONMENT_BANNER = "Your key is set in .env"
_VERSION_NAME = "FINHIVE_KEY_VERSION"
_MASTER_PREFIX = "FINHIVE_MASTER_KEY_V"


class UnreadableValueError(RuntimeError):
    """No loaded key opens an encrypted value. A fixed sentence: it names no value."""

    def __init__(self) -> None:
        super().__init__("an encrypted value could not be read with any loaded key")


class RotationRefused(RuntimeError):
    """A rotation that did not start, or did not finish. `code` is one of
    `key_from_environment`, `another_finhive_open`, `server_ledger` (a hosted ledger is rotated
    with `tools.rotate_server_key`, never here; raised by `Container.rotate_key`),
    `backup_failed` (nothing changed), `key_not_there` or `key_not_saved` (the key's place did
    not give it, or did not take the new one; no row changed), or
    `reencrypt_pending` (the new key is in place but the rows did not move; the next start
    finishes it). The message is the code, nothing else."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class KeyStatus:
    source: str  # "file" or "environment"
    version: int
    rotated_on: date | None
    due_on: date | None
    # None, "due_soon", "overdue" or "environment"; on a hosted server ledger (Q199) None,
    # "due_30", "due_7", "due_2" or "overdue"
    banner: str | None
    backup_exported_on: date | None
    backup_due: bool = False  # a rotation happened and no key backup was downloaded since (Q149)
    hosted: bool = False  # True: a hosted server ledger counts a year from its ledger row (Q199)
    days_left: int | None = None  # hosted only: days to `due_on`, negative once it has passed
    backup_outdated: bool = False  # the last key backup does not hold the key in use now


# ---- rotation.json ----------------------------------------------------------------------------


def _state_path(key_file: Path) -> Path:
    return Path(key_file).parent / STATE_FILE


def _load_state(path: Path) -> dict[str, Any] | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None  # a damaged state file is treated as missing: the next start rewrites it
    return state if isinstance(state, dict) else None


def settled(key_file: Path, version: int) -> bool:
    """False while a rotation to `version` has not finished re-encrypting."""
    state = _load_state(_state_path(Path(key_file)))
    if state is None:
        return version == 1
    return state.get("version") == version and bool(state.get("reencrypted"))


def _save_state(path: Path, state: Mapping[str, Any]) -> None:
    """Write `rotation.json` in one step (a temporary file, then `os.replace`). It holds dates and
    version numbers only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(dict(state), indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def record_backup_export(key_file: Path, today: date, version: int | None = None) -> None:
    """Note the day the owner last exported a key backup, and the key version it holds (shown on
    the Account page). It does
    NOT clear the "download a fresh key backup" banner: the owner may never have seen the words
    (Q183, review N4). `record_backup_saved` does."""
    path = _state_path(key_file)
    state = _load_state(path) or {}
    state["backup_exported_on"] = today.isoformat()
    state["backup_version"] = version
    _save_state(path, state)


def record_backup_saved(key_file: Path) -> None:
    """The owner pressed "I wrote down the 6 words": the banner a rotation raised goes (Q149)."""
    path = _state_path(key_file)
    state = _load_state(path) or {}
    state["backup_due"] = False
    _save_state(path, state)


def new_key_advised(key_file: Path) -> bool:
    """Q249: the key was moved out of FinHive's own folder and has not been replaced since. A copy
    of it may remain on the PC. Worked out from the two records, so that it is also true for an
    owner who chose "Not now" before this was asked again."""
    left = [m.at for m in key_log.read(Path(key_file).parent) if m.action == "set"]
    if not left:
        return False
    rotated = _day((_load_state(_state_path(key_file)) or {}).get("rotated_on"))
    return rotated is None or rotated < max(left).astimezone().date()


def _backup_outdated(state: Mapping[str, Any], version: int) -> bool:
    """A backup noted without its version (before this was kept) is judged by its day. On the day
    of the rotation it counts as old until the owner confirms the words of a new one."""
    exported = _day(state.get("backup_exported_on"))
    if exported is None:
        return False
    if state.get("backup_version") is not None:
        return state["backup_version"] != version
    rotated = _day(state.get("rotated_on"))
    if rotated is None:
        return False
    return exported < rotated or (exported == rotated and state.get("backup_due") is True)


def hosted_status(
    state: HostedKeyState, *, today: date, version: int, exported: date | None = None
) -> KeyStatus:
    """The hosted key (Q199): due a year after the last rotation, with the countdown and the
    banner stage (`due_30`, `due_7`, `due_2`, `overdue`; None before that). Reads only."""
    left = hosted_key_state.days_left(state.due_on, today)
    return KeyStatus(
        "environment",
        version,
        state.rotated_on,
        state.due_on,
        hosted_key_state.stage_for(left),
        exported,
        False,
        True,
        left,
    )


def status(
    *,
    key_file: Path,
    env: Mapping[str, str],
    today: date,
    version: int,
    hosted: HostedKeyState | None = None,
) -> KeyStatus:
    """What the Account page shows. Reads only; a missing state file means "counted from today".
    `hosted` is the ledger row of a hosted server ledger (Q199); without it a key from the
    environment shows the `.env` banner, as the desktop always did."""
    state = _load_state(_state_path(key_file)) or {}
    exported = _day(state.get("backup_exported_on"))
    if key_source(env) == "environment":
        if hosted is not None:
            return hosted_status(hosted, today=today, version=version, exported=exported)
        return KeyStatus("environment", version, None, None, "environment", exported)
    rotated = _day(state.get("rotated_on"))
    since = rotated or _day(state.get("started_on")) or today
    due = since + timedelta(days=ROTATE_EVERY_DAYS)
    banner = None
    if today >= due:
        banner = "overdue"
    elif today >= due - timedelta(days=WARN_DAYS_BEFORE):
        banner = "due_soon"
    backup_due = state.get("backup_due") is True
    return KeyStatus(
        "file",
        version,
        rotated,
        due,
        banner,
        exported,
        backup_due=backup_due,
        backup_outdated=_backup_outdated(state, version),
    )


# ---- re-encryption ----------------------------------------------------------------------------


def _encrypted_tables(conn) -> list[tuple[str, list[str], list[str], list[str], bool]]:
    """(table, primary key columns, `_ct` columns, identity bases with a `_bidx`, has
    `key_version`) for every table that holds an encrypted column."""
    found = []
    inspector = inspect(conn)
    for name in sorted(inspector.get_table_names()):
        names = [c["name"] for c in inspector.get_columns(name)]
        cts = [c for c in names if c.endswith("_ct")]
        if not cts:
            continue
        pk = inspector.get_pk_constraint(name)["constrained_columns"]
        if not pk:
            raise RuntimeError("an encrypted table has no primary key")
        bases = [c[: -len("_ct")] for c in cts if f"{c[: -len('_ct')]}_bidx" in names]
        found.append((name, pk, cts, bases, "key_version" in names))
    return found


def _open(blob: bytes, keys: list[tuple[int, bytes]]) -> tuple[str, int]:
    for version, key in keys:
        try:
            return decrypt_field(bytes(blob), key), version
        except DecryptionError:
            continue
    raise UnreadableValueError


def reencrypt(engine: Engine, ring: KeyRing) -> int:
    """Bring every encrypted cell under `ring`'s current key. Returns how many rows changed.

    One transaction, write-locked from its start: either every row moves or none does. A row
    already wholly under the current key is left alone, so running it again (finishing a
    rotation that was cut off) only does what is left."""
    current = ring.current_version
    order = [current, *sorted(v for v in ring.masters if v != current)]
    keys = [(v, ring.key_data(v)) for v in order]
    new_data, new_index = ring.key_data(current), ring.key_index(current)
    changed = 0
    with engine.connect() as raw:
        conn = raw.execution_options(**{SQLITE_WRITE_LOCK: True})
        with conn.begin():
            for name, pk, cts, bases, versioned in _encrypted_tables(conn):
                t = table(
                    name,
                    *(column(c) for c in pk),
                    *(column(c, LargeBinary) for c in cts),
                    *(column(f"{b}_bidx", LargeBinary) for b in bases),
                    *((column("key_version"),) if versioned else ()),
                )
                # FOR UPDATE (Postgres; SQLite writes under its own write lock): a writer that
                # still holds the old key cannot change a row between this read and its update.
                stamp = ["key_version"] if versioned else []
                rows_of_table = select(*(t.c[c] for c in (*pk, *cts, *stamp))).with_for_update()
                for row in conn.execute(rows_of_table).all():
                    cells = row._mapping
                    values: dict[str, Any] = {}
                    stale = False
                    for c in cts:
                        if cells[c] is None:
                            continue
                        plain, version = _open(cells[c], keys)
                        stale = stale or version != current
                        values[c] = encrypt_field(plain, new_data)
                        base = c[: -len("_ct")]
                        if base in bases:
                            values[f"{base}_bidx"] = compute_blind_index(
                                plain, new_index, column=base
                            )
                    where = [t.c[k] == cells[k] for k in pk]
                    if not stale:
                        # No value is under an old key, or the row holds none at all (a
                        # `hosted_key_state` row with no reminder address). Its stamp must still
                        # move, or a start without the old key refuses. Not counted: no value moved.
                        if versioned and cells["key_version"] != current:
                            conn.execute(update(t).where(*where).values(key_version=current))
                        continue
                    if versioned:
                        values["key_version"] = current
                    conn.execute(update(t).where(*where).values(**values))
                    changed += 1
    return changed


# ---- rotate -----------------------------------------------------------------------------------


def _next_values(values: Mapping[str, str]) -> tuple[dict[str, str], int]:
    versions = [
        int(k[len(_MASTER_PREFIX) :])
        for k in values
        if k.startswith(_MASTER_PREFIX) and k[len(_MASTER_PREFIX) :].isdigit()
    ]
    new = max(versions, default=0) + 1
    out = {k: v for k, v in values.items() if k != _VERSION_NAME}
    out[f"{_MASTER_PREFIX}{new}"] = b64encode(secrets.token_bytes(32)).decode("ascii")
    out[_VERSION_NAME] = str(new)
    return out, new


def _after_safely(after: Callable[[], None]) -> None:
    try:
        after()
    except Exception as exc:  # noqa: BLE001 - the key rotated; the sign-in key is reported apart
        logger.error("sign-in key not rotated after the key rotation (%s)", type(exc).__name__)


def rotate(
    *,
    engine: Engine,
    key_file: Path,
    backup: Callable[[], object],
    env: Mapping[str, str],
    today: date,
    others_alive: Callable[[], bool],
    adopt_ring: Callable[[KeyRing], None],
    after: Callable[[], None],
    store: KeyStore | None = None,
    in_use: KeyRing | None = None,
) -> int:
    """Rotate now. Returns the new version. Raises `RotationRefused` when it did not start.

    `store` is where the key is kept (default: `key_file` itself); `key_file` stays the anchor of
    `rotation.json`, which never leaves the data folder. `in_use` is the ring FinHive opened
    with: a store that holds another key is refused."""
    if key_source(env) == "environment":
        raise RotationRefused("key_from_environment")
    if others_alive():
        raise RotationRefused("another_finhive_open")
    key_file = Path(key_file)
    state_path = _state_path(key_file)
    store = store if store is not None else LocalKeyFile(key_file)
    with ledger_upgrade_lock(engine):
        try:
            held = key_custody.read_matching(store, in_use)
        except KeyStoreError:
            raise RotationRefused("key_not_there") from None
        try:
            backup()
        except Exception as exc:  # noqa: BLE001 - replaced by a fixed code
            # Q150's audit wording; the exception type only, never its text.
            logger.warning("rotation skipped: backup failed (%s)", type(exc).__name__)
            raise RotationRefused("backup_failed") from None
        values, new = _next_values(held)
        try:
            store.write(values)
            if store.read() != values:  # before one row moves to a key only memory holds
                raise RotationRefused("key_not_saved")
        except KeyStoreError:
            raise RotationRefused("key_not_saved") from None
        ring = load_keys(values)
        adopt_ring(ring)
        state = _load_state(state_path) or {"started_on": today.isoformat()}
        # backup_due: an older key backup lacks the new key, so the owner is asked for a fresh one.
        state.update(
            version=new, reencrypted=False, rotated_on=today.isoformat(), backup_due=True
        )
        _save_state(state_path, state)
        try:
            rows = reencrypt(engine, ring)
        except Exception as exc:  # noqa: BLE001 - replaced by a fixed code (review N2)
            # The key file already holds the new key and every row still reads; the next start
            # finishes the move. "Not rotated" would be wrong, and a retry would add another key.
            logger.error("key rotation not finished: re-encryption failed (%s)", type(exc).__name__)
            raise RotationRefused("reencrypt_pending") from None
        state["reencrypted"] = True
        _save_state(state_path, state)
    logger.warning("key rotated to v%d (%d rows re-encrypted)", new, rows)
    _after_safely(after)
    return new


def at_start_up(
    *,
    engine: Engine,
    key_file: Path,
    ring: KeyRing,
    backup: Callable[[], object],
    env: Mapping[str, str],
    today: date,
    others_alive: Callable[[], bool],
    adopt_ring: Callable[[KeyRing], None],
    after: Callable[[], None],
    store: KeyStore | None = None,
) -> str:
    """Finish a rotation that was cut off, then rotate if one is due. Never raises.

    Returns `"environment"`, `"finished"`, `"rotated"`, `"nothing"`, `"skipped"` (a rotation
    was due but refused) or `"failed"`."""
    if key_source(env) == "environment":
        return "environment"
    state_path = _state_path(key_file)
    outcome = "nothing"
    try:
        state = _load_state(state_path)
        if state is None and ring.current_version == 1:
            state = {"started_on": today.isoformat(), "version": 1, "reencrypted": True}
            _save_state(state_path, state)
        elif (
            state is None
            or state.get("version") != ring.current_version
            or not state.get("reencrypted")
        ):
            with ledger_upgrade_lock(engine):
                rows = reencrypt(engine, ring)
            state = dict(state or {"started_on": today.isoformat()})
            if state.get("version") != ring.current_version:
                state.update(rotated_on=today.isoformat(), backup_due=True)
            state.update(version=ring.current_version, reencrypted=True)
            _save_state(state_path, state)
            logger.warning(
                "key rotated to v%d: finished at start-up (%d rows re-encrypted)",
                ring.current_version,
                rows,
            )
            _after_safely(after)
            outcome = "finished"
        if status(key_file=key_file, env=env, today=today, version=ring.current_version).banner \
                != "overdue":
            return outcome
        rotate(
            engine=engine,
            key_file=key_file,
            backup=backup,
            env=env,
            today=today,
            others_alive=others_alive,
            adopt_ring=adopt_ring,
            after=after,
            store=store,
            in_use=ring,
        )
        return "rotated"
    except RotationRefused as refused:
        if refused.code == "reencrypt_pending":  # it started: the next start finishes it
            logger.error("key rotation failed at start-up (%s)", refused.code)
            return "failed"
        logger.warning("rotation skipped at start-up (%s)", refused.code)
        return "skipped"
    except Exception as exc:  # noqa: BLE001 - start-up goes on; the owner sees the banner
        logger.error("key rotation failed at start-up (%s)", type(exc).__name__)
        return "failed"
