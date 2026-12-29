"""Bring the data of an older version along (the folder and file names changed, Q207).

The app lived in `OLD_APP_FOLDER` and its ledger was `loans.db`. It is `src/FinHive` and
`finhive.db` now. Git and the release zip move the program, never `data/`: without this, an update
would start an empty FinHive beside the real ledger, key and accounts.

`bring_data` runs at start, before the key or the ledger is opened:

- It renames within one disk. Nothing is copied, and nothing is ever overwritten or deleted.
- A marker in the old folder says a move has begun, so a start after a power cut finishes it.
- It refuses, and changes nothing, when the old FinHive is open or when both folders hold data.

`refuse_waiting_data` is for the command-line tools: they must not make a new ledger or key while
the old data still waits. Every message is fixed text: no path, no name, no amount.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from finhive_app import config
from finhive_app.infrastructure import single_instance

logger = logging.getLogger(__name__)

OLD_APP_FOLDER = "Loan Manager"  # on a PC that has not updated yet
OLD_LEDGER = "loans.db"
MARKER = ".moving-to-finhive"
# What makes a data folder somebody's: a ledger, a key or where it is kept, or accounts.
_PRECIOUS = (OLD_LEDGER, "finhive.db", "encryption", "key_location.json", "auth")
_SIDECARS = ("-wal", "-journal")

BOTH = (
    "both the folder of the older version and the new one (src/FinHive/data) hold FinHive "
    "data. Nothing was changed. Ask for help before you start it again: only one of them is right"
)
OLD_OPEN = "the older FinHive is still open. Close its window, then start again"
TWO_LEDGERS = (
    "the data folder holds both loans.db and finhive.db. Nothing was changed. Ask for help before "
    "you start it again: only one of them is right"
)
BUSY_LEDGER = "another program is using the ledger. Close it, then start again"
CUSTOM_LEDGER = (
    "FINHIVE_DB_PATH names a ledger in the folder of the older version. Remove that setting, then "
    "start again: FinHive brings the ledger along by itself"
)
WAITING = (
    "your data is still in the folder of the older version. Start FinHive once, the normal way, to "
    "bring it along, then run this again"
)


class MovedDataError(RuntimeError):
    """The older version's data could not be brought along. One of the fixed sentences above."""


def old_data_dir() -> Path | None:
    """The older version's data folder, or None when this run uses a folder of its own choice."""
    if config.DATA_DIR != config.BASE_DIR / "data":
        return None
    return config.BASE_DIR.parent / OLD_APP_FOLDER / "data"


def _holds_data(folder: Path) -> bool:
    for name in _PRECIOUS:
        path = folder / name
        if path.is_dir() and any(path.iterdir()):
            return True
        if path.is_file():
            return True
    return False


def _waiting(old: Path | None) -> bool:
    return old is not None and old.is_dir() and ((old / MARKER).exists() or _holds_data(old))


def refuse_waiting_data() -> None:
    if _waiting(old_data_dir()):
        raise MovedDataError(WAITING)


def bring_data() -> bool:
    """Move the old data folder's contents here, then give the ledger its new name. True when
    anything moved. The caller holds this folder's instance slot."""
    moved = False
    old = old_data_dir()
    if _waiting(old):
        assert old is not None
        if Path(config.DB_PATH).resolve().is_relative_to(old.resolve()):
            raise MovedDataError(CUSTOM_LEDGER)
        _move_folder(old, config.DATA_DIR)
        moved = True
    return _rename_ledger(config.DATA_DIR) or moved


def _move_folder(old: Path, new: Path) -> None:
    try:
        slot = single_instance.claim(old)
    except single_instance.AlreadyOpenError:
        raise MovedDataError(OLD_OPEN) from None
    try:
        marker = old / MARKER
        if not marker.exists():
            if _holds_data(new):
                raise MovedDataError(BOTH)
            marker.touch()
        new.mkdir(parents=True, exist_ok=True)
        skip = {MARKER, single_instance.SLOT_FOLDER}
        _merge(old, new, skip)
        marker.unlink()
    finally:
        slot.release()
    logger.warning("The data of the older version was moved to the new folder")


def _merge(source: Path, target: Path, skip: set[str]) -> None:
    for item in sorted(source.iterdir()):
        if item.name in skip:
            continue
        there = target / item.name
        if item.is_dir() and there.is_dir():
            _merge(item, there, set())
            item.rmdir()
        else:
            item.rename(there if not os.path.lexists(there) else _beside(there))


def _beside(path: Path) -> Path:
    """A free name next to `path`: an old settings or log file is kept, never written over."""
    number = 1
    while True:
        free = path.with_name(f"{path.stem}-from-old-version-{number}{path.suffix}")
        if not os.path.lexists(free):
            return free
        number += 1


def _rename_ledger(folder: Path) -> bool:
    old, new = folder / OLD_LEDGER, folder / "finhive.db"
    if not old.is_file() or Path(config.DB_PATH).resolve() == old.resolve():
        return False  # nothing to rename, or the owner's own setting names this very file
    if new.exists():
        raise MovedDataError(TWO_LEDGERS)
    # SQLite keeps the last writes in `loans.db-wal` and finds it by the ledger's name. Fold them
    # into the ledger first; closing the only connection then removes the side files.
    try:
        with closing(sqlite3.connect(old, timeout=5)) as ledger:
            busy = ledger.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    except sqlite3.OperationalError:
        raise MovedDataError(BUSY_LEDGER) from None
    if busy or any(
        side.exists() and side.stat().st_size for side in (Path(f"{old}{s}") for s in _SIDECARS)
    ):
        raise MovedDataError(BUSY_LEDGER)
    old.rename(new)
    logger.warning("The ledger file was renamed to finhive.db")
    return True


def main() -> int:
    """The launchers run this first (`python -m finhive_app.infrastructure.moved_data`), so that
    `demo` and `demo-reset` too find the old data already here. 0: go on; 1: stop."""
    try:
        slot = single_instance.claim(config.DATA_DIR)
    except single_instance.AlreadyOpenError:
        return 0  # a running FinHive has done this already; the start itself says it is open
    except OSError as exc:
        print(f"FinHive could not use its data folder ({type(exc).__name__}).", file=sys.stderr)
        return 1
    try:
        if bring_data():
            print("Your data from the older version was brought along.")
    except MovedDataError as exc:
        print(f"FinHive could not start: {exc}.", file=sys.stderr)
        return 1
    except OSError as exc:
        print(
            f"FinHive could not bring your data from the older version ({type(exc).__name__}). "
            "Nothing was deleted. Close every program that uses the FinHive folder, then start "
            "again.",
            file=sys.stderr,
        )
        return 1
    finally:
        slot.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
