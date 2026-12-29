"""Who holds the master key, and moving it (lane KEY; Q212 to Q214).

`current_store` is the one answer to "where is the key": the owner's saved place when there is
one, else the key file in the data folder. Loading, rotation and the key backup all ask it.

Log lines carry fixed words only: never a key, a backup word or a path.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from finhive_app.infrastructure.security import key_location, key_log
from finhive_app.infrastructure.security.key_provider import (
    KeyConfigurationError,
    _key_vars,
    _verify_reads,
    check_key_reads,
    load_keys,
    load_or_create_keys,
)
from finhive_app.infrastructure.security.key_store import (
    KeyDamagedError,
    KeyNotThereError,
    KeyStore,
    KeyStoreError,
    LocalKeyFile,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.engine import Engine

    from finhive.db.keys import KeyRing

logger = logging.getLogger(__name__)

SOURCE = "the saved key place"
_MASTER_PREFIX = "FINHIVE_MASTER_KEY_V"


class OtherKeyError(KeyStoreError):
    """The key at the place is not the one FinHive started with (another drive, say)."""

    code = "other_key"
    sentence = "The key at the saved place is not the one FinHive opened with."


def current_store(location_file: Path, local_key_file: Path) -> KeyStore:
    location = key_location.load(location_file)
    if location is None:
        return LocalKeyFile(local_key_file)
    return key_location.open_store(location)


def ring_of(values: Mapping[str, str]) -> KeyRing:
    try:
        return load_keys(dict(values))
    except KeyConfigurationError:
        raise KeyDamagedError from None


def read_matching(store: KeyStore, ring: KeyRing | None) -> dict[str, str]:
    """The store's key, checked to hold every master FinHive opened with, so that a rotation or
    a backup never works on another FinHive's key."""
    values = store.read()
    if ring is None:
        return values
    held = ring_of(values).masters
    if any(held.get(version) != master for version, master in ring.masters.items()):
        raise OtherKeyError
    return values


def settled_check(values: Mapping[str, str], key_file: Path) -> dict[str, str]:
    """The check values to record for `values`: every master, except the newest one while its
    rotation has not finished, so that the key from before it is still taken."""
    from finhive_app.infrastructure.security import key_rotation  # lazy: it builds on this

    check = key_location.check_values(values)
    current = values.get("FINHIVE_KEY_VERSION", "1")
    if current != "1" and not (current.isdigit() and key_rotation.settled(key_file, int(current))):
        check.pop(current, None)
    return check


def record_check(location_file: Path, key_file: Path, values: Mapping[str, str]) -> None:
    """Add what `values` holds to the saved place's check values. An entry is never changed or
    removed, and a key that does not match adds nothing."""
    try:
        location = key_location.load(location_file)
        if location is None or not key_location.matches(location.check, values):
            return
        before = dict(location.check or {})
        check = {**settled_check(values, key_file), **before}
        if check != before:
            key_location.save(location_file, replace(location, check=check))
    except (OSError, KeyStoreError) as exc:  # the next good start tries again
        logger.warning("the key's check value was not recorded (%s)", type(exc).__name__)


def older_key_reads(values: Mapping[str, str], dbs: list[Path]) -> bool:
    """True when `values`, a key from before a rotation, reads the ledger that is in place: the
    owner put the ledger from before that rotation back. An empty ledger proves nothing."""
    from finhive_app.infrastructure.migrations.encrypt_existing_rows import sample_ciphertext

    try:
        check_key_reads(ring_of(values), dbs, "the key backup")
        return any(sample_ciphertext(db) is not None for db in dbs)
    except (KeyStoreError, KeyConfigurationError):
        return False


def _covers(values: Mapping[str, str], other: Mapping[str, str]) -> bool:
    """True when `values` holds every master `other` holds, the same."""
    masters = {k: v for k, v in _key_vars(other).items() if k.startswith(_MASTER_PREFIX)}
    return all(values.get(name) == value for name, value in masters.items())


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _remove_leftover(
    location_file: Path, local_key_file: Path, store: KeyStore, values: Mapping[str, str]
) -> None:
    """A move that stopped after the place was saved leaves the old copy behind. It goes now that
    the saved place has been read and proven; a copy the place does not cover stays."""
    local = LocalKeyFile(local_key_file)
    folder = getattr(store, "path", None)
    try:
        if not local.exists():
            return  # nothing to remove, so nothing to put back
        if folder is not None and _same_file(local.path, folder):
            return  # the saved place IS the local file: nothing to remove
        if not _covers(values, local.read()):
            logger.warning("an old key file holds a key the saved place lacks: left there")
            return
        local.delete()
    except (OSError, KeyConfigurationError) as exc:
        logger.warning("the old key file could not be removed (%s)", type(exc).__name__)
        return
    _keep_a_copy(location_file, local, store, values)


def _keep_a_copy(
    location_file: Path, local: LocalKeyFile, store: KeyStore, values: Mapping[str, str]
) -> None:
    """The "old copy" just removed was the saved place's key under another name: write it back,
    and if the place cannot take it, keep it in the data folder and ask for a place again."""
    from finhive_app.infrastructure.security import key_move  # lazy: it builds on this module

    if key_move.put_back(store, values):
        return
    if key_move.put_back(local, values):
        location_file.unlink(missing_ok=True)
        logger.error("the key could not be written back to its saved place: kept in FinHive")
        return
    logger.error("the key could not be written back anywhere: restore it from the key backup")


def load_saved_key(
    location_file: Path, *, dbs: list[Path], engine: Engine | None, local_key_file: Path
) -> KeyRing:
    """The key ring from the saved place. Never makes a key: every failure raises."""
    location = key_location.load(location_file)
    if location is None:  # removed between the check and here
        raise KeyNotThereError
    store = key_location.open_store(location)
    try:
        values = store.read()
    except KeyNotThereError:
        found = _on_another_drive(location, dbs, engine)
        if found is None:
            raise
        location, store, values = found
        _remember_new_path(location_file, local_key_file, location)
    if not key_location.matches(location.check, values):
        raise OtherKeyError
    ring = _verify_reads(ring_of(values), dbs, SOURCE, engine)
    protect = getattr(store, "protect", None)
    if protect is not None:
        protect()
    record_check(location_file, local_key_file, values)
    _remove_leftover(location_file, local_key_file, store, values)
    return ring


def _on_another_drive(
    location: key_location.KeyLocation, dbs: list[Path], engine: Engine | None
) -> tuple[key_location.KeyLocation, KeyStore, dict[str, str]] | None:
    """The saved folder on another listed drive, only with a key that matches the check value
    and reads the ledger. A location with no check value is not searched for."""
    from finhive_app.infrastructure.security import key_places

    if not location.check:
        return None
    for folder in key_places.same_folder_elsewhere(location.path, key_places.list_places()):
        try:
            moved = replace(location, path=key_location.check_new_place(folder))
            store = key_location.open_store(moved)
            values = store.read()
            if not key_location.matches(moved.check, values):
                continue
            _verify_reads(ring_of(values), dbs, SOURCE, engine)
        except (OSError, KeyStoreError, KeyConfigurationError):
            continue
        return moved, store, values
    return None


def _remember_new_path(
    location_file: Path, local_key_file: Path, location: key_location.KeyLocation
) -> None:
    try:
        key_location.save(location_file, location)
    except OSError as exc:  # this run has the key; the next one searches again
        logger.warning("the key drive's new name was not saved (%s)", type(exc).__name__)
        return
    key_log.record(local_key_file.parent, "moved", None)


def setup_required(env: Mapping[str, str] | None = None) -> bool:
    """True while the key still has to be given its place (Q212, Q214): it is the data folder's
    key file, and no place is saved. A key from the environment, hosted mode and a server
    database are as they were, with no gate."""
    from finhive_app import config

    env = os.environ if env is None else env
    if config.hosted_mode(env) or _key_vars(env) or config.database_url_setting(env):
        return False
    return not key_location.is_saved(config.key_location_file())


def place_in_use(env: Mapping[str, str] | None = None) -> bool:
    """True when this run reads its key from a saved place, so that FinHive can forget the key and
    read it again (the lock, Q243). Not for a key from the environment, hosted mode, a server
    database, or a key that still has no place."""
    from finhive_app import config

    env = os.environ if env is None else env
    if config.hosted_mode(env) or _key_vars(env) or config.database_url_setting(env):
        return False
    return key_location.is_saved(config.key_location_file())


def key_is_there() -> bool:
    """Is the key file at its saved place now? It reads no key. False when that cannot be told."""
    from finhive_app import config

    try:
        return current_store(config.key_location_file(), config.KEY_FILE).exists()
    except (OSError, KeyStoreError):
        return False


def saved_place() -> str | None:
    """The saved folder, for the locked screen and the owner; None when unreadable or unset."""
    from finhive_app import config

    try:
        location = key_location.load(config.key_location_file())
    except KeyStoreError:
        return None
    return None if location is None else location.path


def saved_key_problem(env: Mapping[str, str] | None = None) -> str | None:
    """Why the saved place does not give the key, as a fixed word, or None when it does (or when
    this run does not use a saved place). `missing`, `damaged`, `location_unreadable`,
    `unprotected` or `wrong_key`. It opens no ledger for service: the key check reads one value
    from the database file."""
    from finhive_app import config

    env = os.environ if env is None else env
    if config.hosted_mode(env) or _key_vars(env) or config.database_url_setting(env):
        return None
    if not (
        key_location.is_saved(config.key_location_file()) or key_location.was_lost(config.KEY_FILE)
    ):
        return None
    try:
        load_or_create_keys(env=env)
    except KeyStoreError as exc:
        return {"not_saved": "unprotected", "other_key": "wrong_key"}.get(exc.code, exc.code)
    except KeyConfigurationError:
        return "wrong_key"
    return None
