"""`data/key_location.json`: where the key is kept, and which places are allowed (lane KEY).

The file holds the store kind, the folder and a one-way check value of the masters, never a key.
Once it exists, FinHive NEVER makes a new key: a missing drive, a damaged file or a kind this
version does not know all mean "locked".

A place inside FinHive's folder or its data folder is refused, however it is spelled: `..`, a
symlink, a Windows junction, another case, a UNC or mapped name of the same folder. The text is
resolved, compared without case, and then each existing folder above it is compared with the
forbidden ones by identity (`os.path.samefile`).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from loan_manager.infrastructure.security import key_log
from loan_manager.infrastructure.security.key_provider import _fsync_dir
from loan_manager.infrastructure.security.key_store import (
    FolderKeyStore,
    KeyStore,
    KeyStoreError,
)

VERSION = 1
MAX_PATH_CHARS = 1000
_MASTER_PREFIX = "FINHIVE_MASTER_KEY_V"
_CHECK_DOMAIN = b"finhive key check v1\x00"  # a master is 32 random bytes: nothing to guess


class LocationUnreadableError(KeyStoreError):
    code = "location_unreadable"
    sentence = "FinHive could not read where the master key is kept."


class PlaceRefused(KeyStoreError):
    """A folder that may not hold the key. `code`: `not_a_folder_path`, `inside_finhive` or
    `not_a_folder`."""

    _SENTENCES = {
        "not_a_folder_path": "Type the full path of a folder, from the drive letter.",
        "inside_finhive": "That folder is inside the FinHive folder. Choose a place outside it.",
        "not_a_folder": "That path is a file, not a folder.",
    }

    def __init__(self, code: str) -> None:
        self.code = code
        self.sentence = self._SENTENCES[code]
        super().__init__()


@dataclass(frozen=True)
class KeyLocation:
    store: str
    path: str
    check: Mapping[str, str] | None = field(default=None, compare=False)  # version -> hash


def check_values(values: Mapping[str, str]) -> dict[str, str]:
    """A one-way value per master in the key file variables `values`."""
    return {
        name.removeprefix(_MASTER_PREFIX): hashlib.sha256(
            _CHECK_DOMAIN + value.strip().encode("utf-8")
        ).hexdigest()
        for name, value in values.items()
        if name.startswith(_MASTER_PREFIX)
    }


def matches(check: Mapping[str, str] | None, values: Mapping[str, str]) -> bool:
    """True when `values` holds every master `check` names. Newer masters may be there too: a
    rotation that has not finished must not lock the owner out."""
    held = check_values(values)
    return all(held.get(version) == value for version, value in (check or {}).items())


def is_older(check: Mapping[str, str] | None, values: Mapping[str, str]) -> bool:
    """True when `values` is the owner's key from before a rotation: every master it holds is
    named by `check`, and `check` names more."""
    held = check_values(values)
    named = check or {}
    return bool(held) and not matches(named, values) and held.items() <= named.items()


def is_saved(file: Path) -> bool:
    """True when anything is at `file`, readable or not: then no new key may ever be made."""
    try:
        os.lstat(file)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def was_lost(key_file: Path) -> bool:
    """The key was moved out of FinHive once (the record of moves says so) and the data folder
    has no key file: with no location file this is a lost location, never a first start."""
    key_file = Path(key_file)
    return not key_file.exists() and (key_file.parent / key_log.FILE_NAME).exists()


def load(file: Path) -> KeyLocation | None:
    """The saved place, None when none was ever saved. Raises `LocationUnreadableError`."""
    if not is_saved(file):
        return None
    try:
        doc: Any = json.loads(Path(file).read_text(encoding="utf-8"))
        store, path = doc["store"], doc["path"]
        check = doc.get("check")
        if check is not None and not (
            isinstance(check, dict) and all(isinstance(v, str) for v in check.values())
        ):
            raise ValueError
        if doc["version"] != VERSION or not isinstance(store, str) or not isinstance(path, str):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise LocationUnreadableError from None
    if store != "folder" or not path:
        raise LocationUnreadableError
    return KeyLocation(store, path, check or None)


def save(file: Path, location: KeyLocation) -> None:
    doc: dict[str, Any] = {"version": VERSION, "store": location.store, "path": location.path}
    if location.check:
        doc["check"] = dict(location.check)
    body = json.dumps(doc)
    write_atomically(file, body.encode("utf-8"))


def write_atomically(file: Path, body: bytes) -> None:
    """Write the file in one step (temporary file, flush, `os.replace`)."""
    file = Path(file)
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(f".{file.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as handle:  # noqa: PTH123 - flushed to disk
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, file)
        _fsync_dir(file.parent)  # a power cut must not lose the place after the old key went
    finally:
        tmp.unlink(missing_ok=True)


def open_store(location: KeyLocation) -> KeyStore:
    if location.store != "folder":
        raise LocationUnreadableError
    return FolderKeyStore(location.path)


# ---- which folders may hold the key ----------------------------------------------------------


def _plain(text: str, pathmod: ModuleType) -> str:
    """Comparable spelling: no `\\\\?\\` prefix, no trailing separator, one Unicode form, no
    case. Comparing without case on a case-sensitive disk only ever refuses more."""
    for prefix, instead in (("\\\\?\\UNC\\", "\\\\"), ("\\\\?\\", "")):
        if text.startswith(prefix):
            text = instead + text[len(prefix):]
    text = pathmod.normcase(pathmod.normpath(text))
    return unicodedata.normalize("NFC", text).casefold().rstrip(pathmod.sep)


def _samefile(pathmod: ModuleType, a: str, b: str) -> bool:
    try:
        return pathmod.samefile(a, b)
    except OSError:
        return False


def is_network_or_device(text: str) -> bool:
    """A UNC or device path (`\\\\server\\share`, `\\\\?\\...`, `\\??\\...`), however it is
    slashed. On Windows merely looking at one can send the account's sign-in to that server."""
    return text.strip().replace("/", "\\").startswith(("\\\\", "\\??\\"))


def forbidden_folders() -> list[Path]:
    """Where the key may not be: FinHive's own folder, its data folder, and the folder of the
    ledger this run opens (`FINHIVE_DB_PATH` can put it elsewhere)."""
    from loan_manager import config

    return [config.finhive_folder(), config.DATA_DIR, Path(config.DB_PATH).parent]


def check_new_place(text: str) -> str:
    """The resolved folder for what the owner chose or typed, or `PlaceRefused`."""
    return check_place(text, forbidden_folders())


def check_place(
    text: str,
    forbidden: Iterable[Path | str],
    *,
    pathmod: ModuleType = os.path,
    realpath: Callable[[str], str] | None = None,
    samefile: Callable[[str, str], bool] | None = None,
) -> str:
    """The resolved folder for `text`, or `PlaceRefused`. `pathmod`, `realpath` and `samefile`
    are the OS's answers: a test fakes them to run a Windows branch anywhere."""
    realpath = realpath or pathmod.realpath
    samefile = samefile or (lambda a, b: _samefile(pathmod, a, b))
    text = text.strip()
    if not text or len(text) > MAX_PATH_CHARS or "\x00" in text:
        raise PlaceRefused("not_a_folder_path")
    text = pathmod.expanduser(text)
    if not pathmod.isabs(text):
        raise PlaceRefused("not_a_folder_path")
    try:
        resolved = realpath(text)
    except (OSError, ValueError):
        raise PlaceRefused("not_a_folder_path") from None
    roots = [realpath(str(root)) for root in forbidden]
    candidate = _plain(resolved, pathmod)
    for root in roots:
        plain_root = _plain(root, pathmod)
        if candidate == plain_root or candidate.startswith(plain_root + pathmod.sep):
            raise PlaceRefused("inside_finhive")
    above = resolved
    while True:
        if any(samefile(above, root) for root in roots):
            raise PlaceRefused("inside_finhive")
        parent = pathmod.dirname(above)
        if parent == above:
            break
        above = parent
    if pathmod.exists(resolved) and not pathmod.isdir(resolved):
        raise PlaceRefused("not_a_folder")
    return resolved
