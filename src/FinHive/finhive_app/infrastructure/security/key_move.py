"""Moving the master key to a new place (lane KEY item 5; Q214).

The order is the safety: write the key at the new place (flushed), read it back, prove it reads
the ledger, save the location, read it again through that location, and only then delete the old
copy. A failure at any step leaves the old key working and the old location saved. A place that
already holds a key this ring does not cover is never written over.

Before the move the owner saves a key backup and types two of its words back (`BackupProof`).
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from finhive_app.infrastructure.security import key_backup, key_custody, key_location
from finhive_app.infrastructure.security.key_provider import (
    KeyConfigurationError,
    _fsync_dir,
    _verify_reads,
    check_key_reads,
)
from finhive_app.infrastructure.security.key_store import (
    FolderKeyStore,
    KeyStore,
    KeyStoreError,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.engine import Engine

    from finhive.db.keys import KeyRing

logger = logging.getLogger(__name__)

CHECK_WORDS = (2, 5)  # which of the 6 words the owner types back, counted from 1
PROOF_SECONDS = 30 * 60
PROOF_TRIES = 5


class MoveRefused(Exception):
    """Nothing moved. `code` is one fixed word; no path and no key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Moved:
    old_copy_left: bool  # the new place works; the old file could not be removed
    left_finhive: bool = False  # it was in FinHive's own folder until now: a copy may remain (Q228)


def _fingerprint(values: Mapping[str, str]) -> bytes:
    text = "\n".join(f"{name}={values[name]}" for name in sorted(values))
    return hashlib.sha256(text.encode("utf-8")).digest()


@dataclass
class _Saved:
    fingerprint: bytes
    words: list[str]
    until: float
    tries: int = 0


class BackupProof:
    """The key backup each owner has just been given: its words and which key it holds. In
    memory only, for half an hour, five tries."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._saved: dict[str, _Saved] = {}
        self._lock = threading.Lock()

    def made(self, user_id: str, values: Mapping[str, str], words: str) -> None:
        saved = _Saved(
            _fingerprint(values),
            key_backup.normalise(words).split("."),
            self._now() + PROOF_SECONDS,
        )
        with self._lock:
            self._saved[user_id] = saved

    def check(self, user_id: str, values: Mapping[str, str], typed: Sequence[str]) -> None:
        """`MoveRefused("backup_first")` when there is no fresh backup of exactly this key,
        `MoveRefused("words_wrong")` when the two words are not its words."""
        with self._lock:
            saved = self._saved.get(user_id)
            if (
                saved is None
                or saved.until < self._now()
                or saved.fingerprint != _fingerprint(values)
            ):
                self._saved.pop(user_id, None)
                raise MoveRefused("backup_first")
            expected = [saved.words[n - 1] for n in CHECK_WORDS]
            if [str(word).strip().lower() for word in typed] != expected:
                saved.tries += 1
                if saved.tries >= PROOF_TRIES:
                    del self._saved[user_id]
                raise MoveRefused("words_wrong")

    def forget(self, user_id: str) -> None:
        with self._lock:
            self._saved.pop(user_id, None)


def _same_folder(source: KeyStore, destination: FolderKeyStore) -> bool:
    held = getattr(source, "path", None)
    if held is None:
        return False
    with contextlib.suppress(OSError):
        return os.path.samefile(Path(held).parent, destination.folder)
    return False


def _holds(store: KeyStore, values: Mapping[str, str]) -> bool:
    try:
        return store.read() == values
    except (OSError, KeyStoreError):
        return False


def put_back(store: KeyStore, values: Mapping[str, str]) -> bool:
    """True when `store` holds `values`, writing them from memory if it does not: removing an
    "old copy" takes the key with it when one folder has two names the OS cannot match."""
    if _holds(store, values):
        return True
    try:
        store.write(values)
    except (OSError, KeyStoreError):
        return False
    return _holds(store, values)


def _location_bytes(location_file: Path) -> bytes | None:
    try:
        return location_file.read_bytes()
    except FileNotFoundError:
        return None


def _restore_location(location_file: Path, previous: bytes | None) -> bool:
    """True when what is at `location_file` is what was there before."""
    try:
        if previous is None:
            location_file.unlink(missing_ok=True)
        else:
            key_location.write_atomically(location_file, previous)
        _fsync_dir(location_file.parent)
    except OSError as exc:
        logger.error("the saved key location could not be put back (%s)", type(exc).__name__)
    try:
        return _location_bytes(location_file) == previous
    except OSError:
        return False


def write_and_prove(
    destination: FolderKeyStore,
    values: dict[str, str],
    *,
    location_file: Path,
    dbs: list[Path],
    engine: Engine | None,
    check: Mapping[str, str],
) -> bytes | None:
    """Put `values` at `destination` and make it the saved place, or raise `MoveRefused` with
    the saved place as it was. A key already there that `values` does not cover stays.
    Returns the location file as it was before."""
    try:
        there = destination.exists()
        if there and not key_custody._covers(values, destination.read()):
            raise MoveRefused("key_already_there")
    except KeyStoreError:  # something is there that cannot be read: not ours to replace
        raise MoveRefused("key_already_there") from None
    except OSError:
        raise MoveRefused("not_saved") from None

    def undo() -> None:
        if not there:
            with contextlib.suppress(OSError, KeyStoreError):
                destination.delete()

    try:  # look again now that the folder exists: it may have been swapped since the check
        destination.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_location.check_new_place(str(destination.folder))
    except (OSError, key_location.PlaceRefused):
        raise MoveRefused("not_saved") from None
    try:
        destination.write(values)
        back = destination.read()
    except (OSError, KeyStoreError):
        undo()
        raise MoveRefused("not_saved") from None
    try:
        if back != values:
            raise MoveRefused("not_proven")
        _verify_reads(key_custody.ring_of(back), dbs, key_custody.SOURCE, engine)
    except (KeyStoreError, KeyConfigurationError):
        undo()
        raise MoveRefused("not_proven") from None
    except MoveRefused:
        undo()
        raise

    try:
        previous = _location_bytes(location_file)
    except OSError:  # what is there now could not be put back, so it is not replaced
        undo()
        raise MoveRefused("location_not_saved") from None
    try:
        location = key_location.KeyLocation("folder", str(destination.folder), check)
        key_location.save(location_file, location)
        saved = key_location.load(location_file)
        if saved is None or key_location.open_store(saved).read() != values:
            raise MoveRefused("location_not_saved")
    except (OSError, KeyStoreError, MoveRefused):
        if _restore_location(location_file, previous):
            undo()  # only now: while the new place is still the saved one, its key stays
        raise MoveRefused("location_not_saved") from None
    return previous


def _known_check(location_file: Path) -> dict[str, str]:
    """The check values of the owner's key, none when no location file can say."""
    try:
        location = key_location.load(location_file)
    except KeyStoreError:
        return {}
    return dict((location.check if location else None) or {})


def _check_of(values: Mapping[str, str], key_file: Path | None) -> dict[str, str]:
    if key_file is None:
        return key_location.check_values(values)
    return key_custody.settled_check(values, key_file)


def restore(
    *,
    backup_text: str,
    words: str,
    folder: str,
    location_file: Path,
    dbs: list[Path],
    key_file: Path | None = None,
    check_folder: Callable[[str], str] | None = None,
) -> None:
    """A lost drive: the key backup and its words put the key at a new place. `check_folder`
    looks at the folder only after the backup is proven, so junk learns nothing about a path.
    `MoveRefused`: `wrong_words`, `not_a_backup`, `does_not_open_ledger`, or one of the write's
    own codes. The saved place changes only once the new one is proven."""
    try:
        values = key_backup.open_backup(backup_text, words)
    except key_backup.WrongPassphraseError:
        raise MoveRefused("wrong_words") from None
    except key_backup.NotAKeyBackupError:
        raise MoveRefused("not_a_backup") from None
    known = _known_check(location_file)
    if not key_location.matches(known, values):
        if not key_location.is_older(known, values):
            raise MoveRefused("other_key")
        if not key_custody.older_key_reads(values, dbs):
            raise MoveRefused("does_not_open_ledger")
        known = {}  # the ledger from before the rotation is back: this key alone is its key
    try:
        check_key_reads(key_custody.ring_of(values), dbs, "the key backup")
    except KeyStoreError:
        raise MoveRefused("not_a_backup") from None
    except KeyConfigurationError:
        raise MoveRefused("does_not_open_ledger") from None
    if check_folder is not None:
        folder = check_folder(folder)
    write_and_prove(
        FolderKeyStore(folder),
        values,
        location_file=location_file,
        dbs=dbs,
        engine=None,
        check={**_check_of(values, key_file), **known},
    )


def move(
    *,
    source: KeyStore,
    folder: str,
    ring: KeyRing,
    location_file: Path,
    dbs: list[Path],
    engine: Engine | None = None,
    key_file: Path | None = None,
) -> Moved:
    """Move the key from `source` to `folder` (already checked by `key_location.check_new_place`).
    The caller holds the Container's `key_lock`, so no rotation runs beside this."""
    try:
        values = key_custody.read_matching(source, ring)
    except (OSError, KeyStoreError, KeyConfigurationError):
        raise MoveRefused("key_not_there") from None
    destination = FolderKeyStore(folder)
    if _same_folder(source, destination):
        raise MoveRefused("same_place")
    previous = write_and_prove(
        destination,
        values,
        location_file=location_file,
        dbs=dbs,
        engine=engine,
        check={**_check_of(values, key_file), **_known_check(location_file)},
    )
    # The new place is proven and saved. Only now does the old copy go.
    left = False
    try:
        source.delete()
    except (OSError, KeyStoreError) as exc:
        logger.warning("the key moved, but its old copy stayed (%s)", type(exc).__name__)
        left = True
    if not put_back(destination, values):
        if put_back(source, values):
            _restore_location(location_file, previous)
            raise MoveRefused("not_saved")
        logger.error("the key was removed with its old copy and could not be written back")
        raise MoveRefused("new_copy_lost")
    return Moved(old_copy_left=left)
