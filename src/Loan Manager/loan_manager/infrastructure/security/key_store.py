"""Where the master key is kept: the `KeyStore` port and the folder adapters (lane KEY, Q212).

The key is a set of `NAME=value` lines (every master version and the current one). A store only
reads, writes, deletes and describes them; what the lines mean is `key_provider`'s business. A
password manager, later, is one more class with these five methods and one more `kind` in
`key_location.open_store`. There is no registry and no plug-in system.

Two adapters:

- `LocalKeyFile`: `data/encryption/master_key.key`, where a first start still makes the key. It
  is `key_provider`'s own read and replace, unchanged.
- `FolderKeyStore`: a folder or drive the owner chose, outside FinHive's. It may be a pendrive
  with no access rules (FAT, exFAT) and a rename that is not atomic, so a write goes to
  `master_key.next` first, is read back, and only then takes the key file's name. Whatever stops
  it, one complete copy is left, and `read` finds it.

Errors are fixed sentences with a `code`: never a key, never a path (the errors reach HTTP
answers and log lines).
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from loan_manager.infrastructure.security import windows_acl
from loan_manager.infrastructure.security.key_provider import (
    _KEY_FILE_HEADER,
    KeyConfigurationError,
    _fsync_dir,
    _key_vars,
    _read_key_file,
    load_keys,
    read_key_file_vars,
    replace_key_file,
)

KEY_FILE_NAME = "master_key.key"
NEXT_NAME = "master_key.next"  # a write that has not taken the key file's name yet
END_MARK = "# end of key file"  # a complete `master_key.next` ends with it


class KeyStoreError(KeyConfigurationError):
    """A store could not be used. `code` is what a caller branches on."""

    code = "key_store"
    sentence = "The place of the master key could not be used."

    def __init__(self) -> None:
        super().__init__(self.sentence)


class KeyNotThereError(KeyStoreError):
    code = "missing"
    sentence = "The master key is not at its saved place."


class KeyDamagedError(KeyStoreError):
    code = "damaged"
    sentence = "The master key at its saved place is damaged."


class KeyNotSavedError(KeyStoreError):
    code = "not_saved"
    sentence = "The master key could not be saved and read back at that place."


@dataclass(frozen=True)
class KeyPlace:
    """What a screen shows about a store. `place` is the folder, never a key."""

    kind: str
    place: str
    keeps_access_rules: bool  # False: the drive cannot restrict who reads the file


class KeyStore(Protocol):
    def exists(self) -> bool: ...
    def read(self) -> dict[str, str]: ...
    def write(self, values: Mapping[str, str]) -> None: ...
    def delete(self) -> None: ...
    def describe(self) -> KeyPlace: ...


class LocalKeyFile:
    """The key file in FinHive's own data folder."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.is_file()

    def read(self) -> dict[str, str]:
        if not self.path.exists():
            raise KeyNotThereError
        return read_key_file_vars(self.path)

    def write(self, values: Mapping[str, str]) -> None:
        replace_key_file(self.path, values)

    def delete(self) -> None:
        """Remove the key file and any half-written copy beside it (a crash can leave one)."""
        for stray in self.path.parent.glob(".master_key.*.tmp"):
            stray.unlink(missing_ok=True)
        self.path.unlink(missing_ok=True)
        _fsync_dir(self.path.parent)

    def describe(self) -> KeyPlace:
        return KeyPlace("data_folder", str(self.path.parent), True)


def _complete(values: Mapping[str, str]) -> bool:
    try:
        load_keys(dict(values))
    except KeyConfigurationError:
        return False
    return True


class FolderKeyStore:
    """The key file in a folder or on a drive the owner chose."""

    kind = "folder"

    def __init__(
        self,
        folder: Path | str,
        *,
        keeps_rules: Callable[[Path], bool] | None = None,
        restrict: Callable[..., bool] | None = None,
    ) -> None:
        self.folder = Path(folder)
        self.path = self.folder / KEY_FILE_NAME
        self._next = self.folder / NEXT_NAME
        self._keeps_rules = keeps_rules
        self._restrict = restrict

    # ---- access rules --------------------------------------------------------------------------

    def _rules_kept(self) -> bool:
        check = self._keeps_rules or windows_acl.volume_keeps_access_rules
        probe = self.folder
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        return check(probe)

    def _protect(self, target: Path, *, directory: bool) -> None:
        """Owner-only access where the drive can keep it. A drive that can and then fails is a
        refusal: the key is not left readable by others without the screen saying so."""
        if not self._rules_kept():
            return
        restrict = self._restrict or windows_acl.restrict_to_current_user
        try:
            restrict(target, directory=directory)
        except windows_acl.KeyAccessError:
            raise KeyNotSavedError from None

    def protect(self) -> None:
        """Restrict the key file again, as every start does for the local one (Q92)."""
        if self.path.is_file():
            self._protect(self.path, directory=False)

    def _folder_is_ours(self) -> bool:
        """True when the folder holds nothing but FinHive's key files. Only such a folder gets
        new access rules: the owner may have typed the path of a folder full of other things."""
        try:
            names = {p.name for p in self.folder.iterdir()}
        except OSError:
            return False
        return names <= {KEY_FILE_NAME, NEXT_NAME}

    # ---- the port ------------------------------------------------------------------------------

    def _load(self, path: Path, *, marked: bool) -> dict[str, str] | None:
        """The complete key in `path`, or None. Raises `KeyDamagedError` for a file that is there
        and is not one."""
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            raise KeyDamagedError from None
        if marked and not text.rstrip().endswith(END_MARK):
            raise KeyDamagedError
        try:
            values = _key_vars(_read_key_file(path))
        except KeyConfigurationError:
            raise KeyDamagedError from None
        if not _complete(values):
            raise KeyDamagedError
        return values

    def _best(self) -> tuple[dict[str, str], Path]:
        damaged = False
        for path, marked in ((self.path, False), (self._next, True)):
            try:
                values = self._load(path, marked=marked)
            except KeyDamagedError:
                damaged = True
                continue
            if values is not None:
                return values, path
        if damaged:
            raise KeyDamagedError
        raise KeyNotThereError

    def exists(self) -> bool:
        try:
            self._best()
        except KeyNotThereError:
            return False
        except KeyDamagedError:
            return True
        return True

    def read(self) -> dict[str, str]:
        return self._best()[0]

    def write(self, values: Mapping[str, str]) -> None:
        """Write, flush, read back; only then give the file the key's name."""
        wanted = _key_vars(dict(values))
        body = (
            _KEY_FILE_HEADER + "".join(f"{k}={v}\n" for k, v in wanted.items()) + END_MARK + "\n"
        ).encode()
        try:
            created = not self.folder.exists()
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            if created or self._folder_is_ours():
                self._protect(self.folder, directory=True)
            self._promote_next()
            self._next.unlink(missing_ok=True)
            # A new file or nothing: never through a link someone left under this name.
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            with contextlib.suppress(AttributeError):  # Windows has no such flag
                flags |= os.O_NOFOLLOW
            fd = os.open(self._next, flags, 0o600)
            try:
                self._protect(self._next, directory=False)  # still empty: restrict, then write
                os.write(fd, body)
                os.fsync(fd)
            finally:
                os.close(fd)
            if self._load(self._next, marked=True) != wanted:
                raise KeyNotSavedError
            os.replace(self._next, self.path)
            _fsync_dir(self.folder)
            if self._load(self.path, marked=False) != wanted:
                raise KeyNotSavedError
        except KeyNotSavedError:
            raise
        except (OSError, KeyDamagedError):
            raise KeyNotSavedError from None

    def _promote_next(self) -> None:
        """When `master_key.next` is the only complete copy (a rename that stopped half-way),
        give it the key's name before anything truncates it."""
        try:
            if self._load(self.path, marked=False) is not None:
                return
        except KeyDamagedError:
            pass
        if self._next.is_symlink():  # FinHive never makes one
            return
        try:
            complete = self._load(self._next, marked=True) is not None
        except KeyDamagedError:
            return
        if complete:
            os.replace(self._next, self.path)

    def delete(self) -> None:
        try:
            self._next.unlink(missing_ok=True)
            self.path.unlink(missing_ok=True)
        except OSError:
            raise KeyStoreError from None
        _fsync_dir(self.folder)

    def describe(self) -> KeyPlace:
        return KeyPlace(self.kind, str(self.folder), self._rules_kept())
