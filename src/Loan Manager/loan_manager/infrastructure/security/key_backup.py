"""The encrypted backup of the master key file (lane W-ACCT; Q142, Q143).

The owner downloads one small JSON file from Account settings and keeps it away from this
computer. It holds the key file's variables (every master version and the current one)
encrypted with AES-256-GCM. The 256-bit key comes from argon2id (64 MiB, 3 passes, 4 lanes)
over a passphrase of 6 words from the EFF long list (about 77 bits), which the app shows once
and never stores. The header (format, cipher, KDF settings with the salt, and the nonce) is the
GCM associated data: a changed header does not open.

Restoring is a command, run while FinHive is closed, on a computer that has lost its key file:

    python -m loan_manager.infrastructure.security.key_backup restore <backup file>

It asks for the passphrase, refuses while a FinHive is open (Q160 slots), refuses to replace a
key file that is still there, and writes the key only after proving it reads the ledger.
"""

from __future__ import annotations

import json
import os
import re
import sys
from base64 import b64decode, b64encode
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from finhive.db.keys import KeyRing
from loan_manager.infrastructure.security.key_provider import (
    KeyConfigurationError,
    check_key_reads,
    load_keys,
    replace_key_file,
)

FORMAT = "finhive-key-backup"
FORMAT_VERSION = 1
CIPHER = "AES-256-GCM"
KDF = {"time_cost": 3, "memory_kib": 65536, "parallelism": 4}
_SALT_BYTES = 16
_NONCE_BYTES = 12
# The most a backup file may ask argon2 for. The web's restore takes an uploaded file, and its
# settings are read before anything proves it: without a limit one upload takes all memory.
_KDF_LIMITS = {"time_cost": 10, "memory_kib": 128 * 1024, "parallelism": 16}


class KeyBackupError(Exception):
    """A backup that could not be used. Messages are fixed sentences: no key, no path."""


class WrongPassphraseError(KeyBackupError):
    def __init__(self) -> None:
        super().__init__("that passphrase does not open this key backup")


class NotAKeyBackupError(KeyBackupError):
    def __init__(self) -> None:
        super().__init__("that file is not a FinHive key backup")


class OtherKeyBackupError(KeyBackupError):
    def __init__(self) -> None:
        super().__init__("this backup is of another key, not the one FinHive was using")


class KeyFileExistsError(KeyBackupError):
    def __init__(self) -> None:
        super().__init__("a key file is already in place")


def normalise(words: str) -> str:
    """The passphrase as generated: lower case, words joined by "." (typed spaces count too)."""
    return ".".join(w for w in re.split(r"[\s.]+", words.strip().lower()) if w)


def backup_filename(today: date) -> str:
    return f"finhive-key-backup-{today.isoformat()}.json"


def _derive(words: str, salt: bytes, kdf: Mapping[str, Any]) -> bytes:
    return hash_secret_raw(
        secret=normalise(words).encode("utf-8"),
        salt=salt,
        time_cost=int(kdf["time_cost"]),
        memory_cost=int(kdf["memory_kib"]),
        parallelism=int(kdf["parallelism"]),
        hash_len=32,
        type=Type.ID,
    )


def _aad(header: Mapping[str, Any]) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


def export_backup(
    values: Mapping[str, str], words: str, kdf: Mapping[str, int] | None = None
) -> str:
    """The backup file's text for the key file variables `values`."""
    settings = dict(KDF if kdf is None else kdf)
    salt, nonce = os.urandom(_SALT_BYTES), os.urandom(_NONCE_BYTES)
    header = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "cipher": CIPHER,
        "kdf": {"name": "argon2id", **settings, "salt": b64encode(salt).decode("ascii")},
        "nonce": b64encode(nonce).decode("ascii"),
    }
    plaintext = "".join(f"{k}={v}\n" for k, v in values.items()).encode("utf-8")
    sealed = AESGCM(_derive(words, salt, settings)).encrypt(nonce, plaintext, _aad(header))
    return json.dumps({**header, "ciphertext": b64encode(sealed).decode("ascii")}, indent=2)


def open_backup(text: str, words: str) -> dict[str, str]:
    """The key file variables in a backup. Raises `NotAKeyBackupError` or
    `WrongPassphraseError` (a wrong passphrase and a changed header look the same)."""
    try:
        doc = json.loads(text)
        if not isinstance(doc, dict) or doc.get("format") != FORMAT:
            raise NotAKeyBackupError
        header = {k: doc[k] for k in ("format", "version", "cipher", "kdf", "nonce")}
        kdf = header["kdf"]
        if doc["version"] != FORMAT_VERSION or doc["cipher"] != CIPHER:
            raise NotAKeyBackupError
        if not isinstance(kdf, dict) or kdf.get("name") != "argon2id":
            raise NotAKeyBackupError
        if not all(1 <= int(kdf[name]) <= limit for name, limit in _KDF_LIMITS.items()):
            raise NotAKeyBackupError
        salt, nonce = b64decode(kdf["salt"]), b64decode(header["nonce"])
        sealed = b64decode(doc["ciphertext"])
    except NotAKeyBackupError:
        raise
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        raise NotAKeyBackupError from None
    try:
        key = _derive(words, salt, kdf)
        plaintext = AESGCM(key).decrypt(nonce, sealed, _aad(header)).decode("utf-8")
    except (InvalidTag, ValueError, KeyError, TypeError):
        raise WrongPassphraseError from None
    except Exception:  # noqa: BLE001 - argon2 refusing an altered setting: the header changed
        raise WrongPassphraseError from None
    values = {}
    for line in plaintext.splitlines():
        name, _, value = line.partition("=")
        values[name] = value
    return values


def restore(
    text: str, words: str, *, key_file: Path, db_paths: Iterable[Path | str]
) -> KeyRing:
    """Write the key file from a backup. Refuses a key file that is still there
    (`KeyFileExistsError`) and a key that cannot read a database in `db_paths`
    (`KeyConfigurationError`); nothing is written then."""
    values = open_backup(text, words)
    key_file = Path(key_file)
    if key_file.exists():
        raise KeyFileExistsError
    ring = check_key_reads(load_keys(values), db_paths, "the key backup")
    replace_key_file(key_file, values)
    return ring


# ---- the restore command ----------------------------------------------------------------------

USAGE = "usage: python -m loan_manager.infrastructure.security.key_backup restore <backup file>"
ALREADY_OPEN = (
    "FinHive is already open.\n"
    "Close FinHive (and FinHive Web), then run the restore again."
)


ROTATION_BACKUP_PREFIX = "before-key-rotation-"


def newest_before_rotation_backup(backup_dir: Path) -> str | None:
    """The file NAME (never the path) of the newest ledger backup a rotation made before it
    moved the ledger to a new key (`before-key-rotation-<YYYYmmdd_HHMMSS>.db`), or None. Its
    rows are under the key the rotation replaced, which an older key backup holds (Q183)."""
    try:
        names = [
            p.name
            for p in Path(backup_dir).glob(f"{ROTATION_BACKUP_PREFIX}*.db")
            if p.is_file()
        ]
    except OSError:
        return None
    return max(names, default=None)  # the stamp sorts by time


def _ask_passphrase() -> str:
    import getpass

    return getpass.getpass("Passphrase (the 6 words shown when the backup was made): ")


def main(
    argv: Sequence[str],
    *,
    data_dir: Path | None = None,
    key_file: Path | None = None,
    db_paths: Iterable[Path | str] | None = None,
    backup_dir: Path | None = None,
    location_file: Path | None = None,
) -> int:
    from loan_manager import config
    from loan_manager.infrastructure import single_instance
    from loan_manager.infrastructure.security import key_location

    if location_file is None and key_file is None:
        location_file = config.key_location_file()

    if len(argv) != 2 or argv[0] != "restore":
        print(USAGE, file=sys.stderr)
        return 2
    try:
        slot = single_instance.claim(config.DATA_DIR if data_dir is None else data_dir)
    except single_instance.AlreadyOpenError:
        print(ALREADY_OPEN, file=sys.stderr)
        return 1
    try:
        try:
            text = Path(argv[1]).read_text(encoding="utf-8")
        except OSError:
            print("The backup file could not be read.", file=sys.stderr)
            return 1
        target = Path(config.KEY_FILE if key_file is None else key_file)
        saved = location_file is not None and key_location.is_saved(location_file)
        dbs = [Path(db) for db in ([config.DB_PATH] if db_paths is None else db_paths)]
        try:
            if saved:
                _refuse_when_the_saved_place_has_it(location_file, target)
            words = _ask_passphrase()
            if saved:
                _refuse_another_key(location_file, text, words, dbs)
            restore(
                text,
                words,
                key_file=target,
                db_paths=dbs,
            )
            if saved:  # the key is in the data folder again: FinHive asks for a new place
                location_file.unlink(missing_ok=True)
        except KeyFileExistsError:
            print(
                "A key file is already in place, so nothing was written. Restore only "
                "replaces a lost key: move the current one aside first if you mean to.",
                file=sys.stderr,
            )
            return 1
        except KeyBackupError as exc:
            print(f"Nothing was restored: {exc}.", file=sys.stderr)
            return 1
        except KeyConfigurationError:
            print(
                "Nothing was restored: the key in this backup does not read this ledger.",
                file=sys.stderr,
            )
            newest = newest_before_rotation_backup(
                config.BACKUP_DIR if backup_dir is None else backup_dir
            )
            if newest is not None:  # Q183: a rotation since this key backup moved the ledger
                print(
                    "The ledger was probably moved to a newer key after this backup was made. "
                    f"The newest ledger backup from before a key rotation is {newest} in the "
                    "backups folder, and this key may read it. Restore that ledger backup, then "
                    "run this restore again. Rows written after it are not in it.",
                    file=sys.stderr,
                )
            return 1
        print("The key was restored. Start FinHive as usual.")
        return 0
    finally:
        slot.release()


def _refuse_another_key(location_file: Path, text: str, words: str, dbs: list[Path]) -> None:
    from loan_manager.infrastructure.security import key_custody, key_location
    from loan_manager.infrastructure.security.key_store import KeyStoreError

    try:
        location = key_location.load(location_file)
    except KeyStoreError:
        return
    if location is None:
        return
    values = open_backup(text, words)
    if key_location.is_older(location.check, values):
        if key_custody.older_key_reads(values, dbs):
            return  # the ledger from before the rotation is back
        raise KeyConfigurationError("the backup is from before a key rotation")
    if not key_location.matches(location.check, values):
        raise OtherKeyBackupError


def _refuse_when_the_saved_place_has_it(location_file: Path, key_file: Path) -> None:
    from loan_manager.infrastructure.security import key_custody
    from loan_manager.infrastructure.security.key_store import KeyStoreError

    try:
        there = key_custody.current_store(location_file, key_file).exists()
    except KeyStoreError:
        return
    if there:
        raise KeyFileExistsError


if __name__ == "__main__":  # pragma: no cover - the command line
    sys.exit(main(sys.argv[1:]))
