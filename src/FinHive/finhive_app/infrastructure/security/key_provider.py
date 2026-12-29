"""Master-key loading for the desktop app (KCH-226, ARB D-15).

`finhive.db.keys.load_key_ring` already reads `FINHIVE_MASTER_KEY_V<n>` and
`FINHIVE_KEY_VERSION` from the environment, derives `key_data` and `key_index`
via HKDF, and raises `ConfigError` on anything missing or malformed. This module
does not reimplement any of that. It does two things that layer above it:

1. Turns a configuration failure into an actionable startup message, because
   the person hitting it is the single desktop user, not an operator reading a
   stack trace.
2. Gives `Container` one call site, so swapping the key source later -- the OS
   keychain, per the written trigger in ARB D-15 -- is a change to this file and
   nothing else.

No provider registry and no factory. There is one source today; ARB D-15 records
the trigger for adding a second (a second user, a hosted deployment, or the
database file leaving this machine).

**Where the key comes from (F-006).** The environment first (macOS users who
put it in `ops/.env.local`, which `run_mac.sh` sources), else the key file
`data/encryption/master_key.key`, else a new key is created in that file on
first launch -- never when a database already holds encrypted data, because
a new key cannot read it. A key that lived only in one PowerShell window was
lost with the window, and blocking a first-time user until they set up a
password manager is a failure mode, not a safeguard.

**The master key is INTERIM, and its limit is written down rather than implied.**
It lives beside the database file (key file or `ops/.env.local`), so it defends
a stolen database copy or a synced database file and NOT an attacker with read
access to this home directory. That is a deliberate, recorded trade for a
single-user prototype (ARB D-15).
"""

from __future__ import annotations

import base64
import os
import secrets
import sqlite3
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from finhive_app.infrastructure.security import windows_acl

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.engine import Engine

    from finhive.db.keys import KeyRing


class KeyConfigurationError(RuntimeError):
    """The master key is missing or unusable, so nothing may be written.

    Raised at startup, never mid-write: a partially-configured key would
    encrypt some rows with a key that vanishes on the next launch, which is
    indistinguishable from data loss.
    """


_SETUP_HELP = (
    "Encryption at rest is mandatory (ARB D-15) and the app cannot start "
    "without its master key.\n\n"
    "Normally there is nothing to set up: on first launch the app creates the "
    "key in src/FinHive/data/encryption/master_key.key and reuses it on "
    "every launch after that. Keep a copy of that file somewhere else (a USB "
    "drive or a password manager), apart from your database backups.\n\n"
    "A key can also come from the environment, which takes priority over the "
    "file: FINHIVE_KEY_VERSION=1 and FINHIVE_MASTER_KEY_V1=<base64 of 32 "
    "random bytes>. run_mac.sh loads these from ops/.env.local.\n\n"
    "Losing the key makes every encrypted row unreadable and there is no "
    "recovery path."
)


def load_keys(env: Mapping[str, str] | None = None) -> KeyRing:
    """Return the configured `KeyRing`, or fail with something actionable.

    `env` is injectable so tests never touch the real environment.
    """
    try:
        from finhive.db.keys import ConfigError, load_key_ring
    except ImportError as exc:  # missing `cryptography`, or finhive not installed
        raise KeyConfigurationError(
            f"Cannot load the encryption module: {exc}.\n\n"
            "The desktop app depends on the finhive package and on "
            "`cryptography`. Install them into this virtualenv:\n"
            "    pip install -r requirements.txt\n\n"
            "If finhive itself is missing, install the repository root as an "
            "editable package:\n"
            "    pip install -e ../.."
        ) from exc

    try:
        return load_key_ring(env)
    except ConfigError as exc:
        raise KeyConfigurationError(f"{exc}\n\n{_SETUP_HELP}") from exc


# --- Process-wide active key, for the ORM<->DB encryption boundary --------
#
# `encrypted_types.py`'s TypeDecorators run inside SQLAlchemy's bind/result
# machinery, far from any call site that has a `Container` in scope, so they
# cannot take the key ring as a constructor argument the way a repository
# could. This module-level slot is the one place they reach instead.
#
# `Container.get_key_ring()` calls `set_active_key_ring` immediately after
# `load_keys()` succeeds, so the app's existing startup path (main.py step 3a
# already calls `get_key_ring()` before anything can write) wires this up
# with no additional call site. Deliberately just one variable and one
# accessor -- no registry, no provider abstraction, because there is exactly
# one key source today (see the module docstring).

_active: KeyRing | None = None


def set_active_key_ring(ring: KeyRing | None) -> None:
    """Make `ring` the key the encrypted-column TypeDecorators use.

    Called by `Container.get_key_ring()` after a successful load. `None`
    clears it, which tests use to assert the no-active-key failure mode
    (`active_key_data` raising `KeyConfigurationError`) in isolation.
    """
    global _active
    _active = ring


def has_active_key_ring() -> bool:
    """True while a key is open: False before the first load, and after a lock."""
    return _active is not None


def active_key_data() -> bytes:
    """The 32-byte AES-GCM key the encrypted-column TypeDecorators bind and
    decrypt with.

    Raises `KeyConfigurationError` rather than ever falling back to writing
    or reading plaintext -- a decorator invoked before the key ring is wired
    up (or after it was cleared) must fail loudly, the same contract
    `load_keys` gives the rest of startup.
    """
    if _active is None:
        raise KeyConfigurationError(
            "No active key ring is set -- Container.get_key_ring() must run "
            "before any encrypted column is read or written.\n\n"
            f"{_SETUP_HELP}"
        )
    return _active.key_data()


def active_key_index() -> bytes:
    """The 32-byte HMAC key the identity-column blind-index hooks and
    equality filters use (KCH-227/229, ADR-2.3).

    Deliberately a *separate* accessor from `active_key_data`, not a
    parameter on it: `KeyRing.key_index()` is derived independently from
    the master via its own HKDF info string, precisely so leaking
    `key_data` (which every encrypt/decrypt call touches) never also
    leaks `key_index` -- see `test_key_index_derives_from_the_master_not_from_key_data`
    in `tests/unit/test_key_provider.py`. Raises `KeyConfigurationError`
    on the same no-active-key condition as `active_key_data`.
    """
    if _active is None:
        raise KeyConfigurationError(
            "No active key ring is set -- Container.get_key_ring() must run "
            "before any blind index is computed or queried.\n\n"
            f"{_SETUP_HELP}"
        )
    return _active.key_index()


def active_sign_in_key(salt: bytes) -> bytes:
    """The key that signs sign-in tokens (Q241), from the current master and a stored salt."""
    if _active is None:
        raise KeyConfigurationError(f"No active key ring is set.\n\n{_SETUP_HELP}")
    return _active.key_sign_in(salt)


def active_key_version() -> int:
    """The key version new ciphertext is being written under.

    Rows stamp this into their `key_version` column so a later rotation can
    tell which master produced them. Before KCH-227's follow-up fix that
    column was a hardcoded `default=1`, which recorded a version the row was
    not necessarily encrypted under -- worse than not recording one, because
    it looks authoritative.
    """
    if _active is None:
        raise KeyConfigurationError(
            "No active key ring is set -- Container.get_key_ring() must run "
            "before any encrypted column is written.\n\n"
            f"{_SETUP_HELP}"
        )
    return _active.current_version


def candidate_key_data() -> list[bytes]:
    """Every loaded master's `key_data`, current version FIRST.

    This is what makes rotation actually work. `finhive/db/keys.py` promises:
    "Rows not yet migrated keep decrypting under their existing key_version
    for as long as that version's master stays loaded." Decrypting only with
    `active_key_data()` breaks that promise -- bumping FINHIVE_KEY_VERSION
    would make every pre-rotation row permanently unreadable.

    A `TypeDecorator.process_result_value` receives only its own column's
    bytes, never the sibling `key_version`, and the stored blob is bare
    `iv || ciphertext || tag` with no version header -- so the decorator
    cannot look the version up. Trying each loaded master instead is sound
    because AES-GCM's authentication tag is the discriminator: a wrong key
    fails the tag check rather than returning wrong plaintext, so there are
    no false positives to worry about.

    Ordered current-first so the common case is one attempt. With a single
    configured key -- today's state -- this is exactly as cheap as before.
    """
    if _active is None:
        raise KeyConfigurationError(
            "No active key ring is set -- Container.get_key_ring() must run "
            "before any encrypted column is read.\n\n"
            f"{_SETUP_HELP}"
        )
    current = _active.current_version
    versions = [current] + sorted(v for v in _active.masters if v != current)
    return [_active.key_data(v) for v in versions]


def candidate_key_index() -> list[bytes]:
    """Every loaded master's `key_index`, current version FIRST.

    The read-side counterpart to `candidate_key_data`, and it exists because
    of a failure found by actually rotating a key rather than reasoning about
    it: with only `active_key_index()`, a row whose `_bidx` was computed
    under v1 stops matching any filter the moment the ring advances to v2.

    That failure is SILENT -- the query is valid, it simply returns zero
    rows, so the user sees "no securities matched" for a ledger that is fully
    intact and still decryptable. A filter must therefore match a row
    indexed under ANY loaded version, which is an `IN` over these values.
    Unlike `candidate_key_data`, there is no authentication tag to tell a
    right index from a wrong one, so this cannot be a try-each loop -- the
    match itself has to span the versions.
    """
    if _active is None:
        raise KeyConfigurationError(
            "No active key ring is set -- Container.get_key_ring() must run "
            "before any blind index is queried.\n\n"
            f"{_SETUP_HELP}"
        )
    current = _active.current_version
    versions = [current] + sorted(v for v in _active.masters if v != current)
    return [_active.key_index(v) for v in versions]



# --- The key file (F-006) ---------------------------------------------------

_VERSION_NAME = "FINHIVE_KEY_VERSION"
_MASTER_PREFIX = "FINHIVE_MASTER_KEY_V"

_KEY_FILE_HEADER = """\
# FinHive master encryption key.
# Created automatically on first launch. The app reads it on every start.
#
# BACK THIS FILE UP somewhere other than this computer (USB drive, password
# manager), separately from your database backups. Without it your encrypted
# ledger can never be read again. Do not edit it and never share or commit it.
"""


def _key_vars(values: Mapping[str, str]) -> dict[str, str]:
    return {
        k: v for k, v in values.items()
        if k == _VERSION_NAME or k.startswith(_MASTER_PREFIX)
    }


def _read_key_file(path: Path) -> dict[str, str]:
    """`NAME=value` lines; `#` comments, blank lines, `export `, quotes, CRLF
    and a Notepad BOM tolerated. Errors name the line, never its value."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise KeyConfigurationError(f"Cannot read the key file {path}: {exc}") from exc
    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        name, sep, value = line.partition("=")
        if not sep:
            raise KeyConfigurationError(
                f"The key file {path} is damaged: line {number} is not NAME=value.\n\n"
                "Restore it from your backup. Do not delete it: a new key "
                "cannot read data the old one encrypted."
            )
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


def _fsync_dir(directory: Path) -> None:
    """Make the new directory entry durable (POSIX); a no-op where a
    directory cannot be opened (Windows)."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _create_key_file(path: Path) -> tuple[dict[str, str], bool]:
    """Write a new key file, or adopt the one a concurrent launch just wrote.

    Returns (key variables, created). The new key goes to a unique temporary
    file, is fsynced, and is then published with `os.link`, which fails if
    `path` already exists -- so two first launches at once both end up
    holding the ONE key on disk (Opus review of F-006, #1), and an existing
    file is never overwritten. Where hard links are unsupported (e.g. FAT),
    `O_EXCL` on the final path gives the same exclusivity.
    """
    import tempfile

    values = {
        _VERSION_NAME: "1",
        f"{_MASTER_PREFIX}1": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
    }
    body = (_KEY_FILE_HEADER + "".join(f"{k}={v}\n" for k, v in values.items())).encode()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # POSIX modes do not bind Windows on every Python and drive (#105, Q18): restrict the folder
    # to this user BEFORE any key byte exists, so the key is born into a folder nobody else can
    # read. A failure stops here.
    _restrict_or_refuse(path.parent, directory=True)

    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".master_key.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        os.write(fd, body)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        # The access list belongs to the FILE, not to its name, so restricting the temporary
        # file before `os.link` gives the published key its access list from the first instant.
        # Nothing is restricted or removed after the link (review S6): a key that another
        # launch has adopted is never touched by this launch's failure.
        _restrict_or_refuse(tmp, directory=False)
        try:
            os.link(tmp, path)
        except FileExistsError:
            return _read_key_file(path), False
        except OSError:
            try:
                out = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                return _read_key_file(path), False
            try:
                _restrict_or_refuse(path, directory=False)  # still empty: restrict, then write
                os.write(out, body)
                os.fsync(out)
            except BaseException:
                os.close(out)
                path.unlink(missing_ok=True)  # ours (O_EXCL made it) and holds no key yet
                raise
            os.close(out)
    finally:
        if fd >= 0:
            os.close(fd)
        tmp.unlink(missing_ok=True)
    _fsync_dir(path.parent)
    return values, True


def key_source(env: Mapping[str, str] | None = None) -> str:
    """`"environment"` when any FINHIVE key variable is set (it wins over the file, see
    `load_or_create_keys`), else `"file"`. Lane W-ACCT: a key from the environment is never
    rotated by the app."""
    return "environment" if _key_vars(os.environ if env is None else env) else "file"


def read_key_file_vars(path: Path) -> dict[str, str]:
    """The key file's FINHIVE_* variables (lane W-ACCT: rotation and the key backup)."""
    return _key_vars(_read_key_file(path))


def replace_key_file(path: Path, values: Mapping[str, str]) -> None:
    """Replace the key file with `values` in one step (lane W-ACCT key rotation and restore).

    The new text goes to a temporary file in the same folder, is fsynced, is restricted to the
    current Windows user, and only then replaces the old file with `os.replace` (atomic on POSIX
    and on NTFS). A crash leaves either the old file or the new one, never half of either; a
    failed restriction leaves the old file untouched."""
    import tempfile

    body = (_KEY_FILE_HEADER + "".join(f"{k}={v}\n" for k, v in values.items())).encode()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _restrict_or_refuse(path.parent, directory=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".master_key.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        try:
            os.write(fd, body)
            os.fsync(fd)
        finally:
            os.close(fd)
        _restrict_or_refuse(tmp, directory=False)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    _fsync_dir(path.parent)


_ACCESS_HELP = (
    "Run FinHive from a folder inside your user profile on an NTFS drive (a drive "
    "that cannot hold access rules, such as FAT or exFAT, cannot be used), or give your own "
    "account full control of the data folder, then start it again."
)


def _restrict_or_refuse(target: Path, *, directory: bool) -> None:
    """Restrict a NEW key file's temporary copy, or the folder it goes in, to the current
    Windows user (a no-op elsewhere). A failure never passes silently: key creation stops
    with a message that says what to do. It holds no exception text and no path."""
    try:
        windows_acl.restrict_to_current_user(target, directory=directory)
    except windows_acl.KeyAccessError as exc:
        what = "the folder for the master key" if directory else "the new master key file"
        raise KeyConfigurationError(
            f"Could not restrict {what} to your Windows account, so no key was created.\n"
            f"({exc})\n\n{_ACCESS_HELP}"
        ) from None


def _restrict_existing(target: Path, *, directory: bool) -> None:
    """Restrict an EXISTING key file, or its folder, to the current Windows user, on every
    launch (Q92). Safe to repeat. A failure refuses the key: the app does not run with a key
    anyone else may read. It NEVER deletes the key, and it says so."""
    try:
        windows_acl.restrict_to_current_user(target, directory=directory)
    except windows_acl.KeyAccessError as exc:
        what = "the folder of the master key" if directory else "the master key file"
        raise KeyConfigurationError(
            f"Could not restrict {what} to your Windows account, so it was not used. "
            f"Nothing was deleted.\n({exc})\n\n{_ACCESS_HELP}"
        ) from None


def _ledger_tables() -> list:
    """Every table the ledger's ORM metadata knows that can hold ciphertext: the ledger's own
    (`Base`) and the server-only ones (`HostedBase`: `hosted_key_state`, lane KEYDUE). C3 N2: the
    start-up check used to walk `Base` alone and never saw the second kind. The check runs before
    the upgrade, so the three tables of Q207 are listed under their old names too."""
    from sqlalchemy import MetaData

    from finhive_app.infrastructure.database.models import Base, HostedBase
    from finhive_app.infrastructure.database.schema import RENAMED_TABLES

    before = MetaData()
    old = [Base.metadata.tables[new].to_metadata(before, name=o) for o, new in RENAMED_TABLES.items()]
    return [*Base.metadata.sorted_tables, *old, *HostedBase.metadata.sorted_tables]


def sample_ciphertext_in_engine(engine: Engine) -> bytes | None:
    """One stored `_ct` blob from the ledger behind `engine` (SQLite or Postgres), or None when
    it holds none. The tables and columns come from the ORM's own metadata, so a table that moved
    to another schema is still found; no SQL is written by hand. STACK-FIX item 2 (PG review S2):
    the start-up key check used to open database FILES only, so on Postgres it saw nothing."""
    from sqlalchemy import LargeBinary, column, inspect, select, table

    with engine.connect() as conn:
        inspector = inspect(conn)
        for model_table in _ledger_tables():
            sealed = [c.name for c in model_table.columns if c.name.endswith("_ct")]
            if not sealed or not inspector.has_table(model_table.name, schema=model_table.schema):
                continue
            # C2 review N1: a ledger from before a migration lacks the columns it added, and the
            # check runs before the upgrade. Read only what the table has, so an older ledger gets
            # the key check and not a raw driver error.
            have = {c["name"] for c in inspector.get_columns(model_table.name, model_table.schema)}
            sealed = [name for name in sealed if name in have]
            for name in sealed:
                # plain bytes, not the model's decrypting type: this is the check of the key
                raw = column(name, LargeBinary)
                source = table(model_table.name, raw, schema=model_table.schema)
                row = conn.execute(
                    select(raw).select_from(source).where(raw.is_not(None)).limit(1)
                ).first()
                if row is not None and isinstance(row[0], bytes | memoryview):
                    return bytes(row[0])
    return None


def key_versions_in_engine(engine: Engine) -> set[int]:
    """Every `key_version` stamped on a row of the ledger behind `engine`, through the ORM's own
    metadata (lane KEYROT item 2). During a key rotation the ledger holds rows under two versions,
    and the one stored value `sample_ciphertext_in_engine` returns may be under the new one."""
    from sqlalchemy import column, inspect, select, table

    found: set[int] = set()
    with engine.connect() as conn:
        inspector = inspect(conn)
        for model_table in _ledger_tables():
            if "key_version" not in model_table.columns:
                continue
            if not inspector.has_table(model_table.name, schema=model_table.schema):
                continue
            version = column("key_version")
            source = table(model_table.name, version, schema=model_table.schema)
            rows = conn.execute(select(version).select_from(source).distinct()).all()
            found.update(int(row[0]) for row in rows if row[0] is not None)
    return found


def unversioned_ciphertext_in_engine(engine: Engine) -> list[bytes]:
    """One stored `_ct` value per encrypted column of every table that has NO `key_version`
    column (`reports.user_request_ct`, C3 N2). Such a value names no key, so the check tries each
    loaded master on it; one value per column is enough to tell a missing key."""
    from sqlalchemy import LargeBinary, column, inspect, select, table

    found: list[bytes] = []
    with engine.connect() as conn:
        inspector = inspect(conn)
        for model_table in _ledger_tables():
            if "key_version" in model_table.columns:
                continue
            if not inspector.has_table(model_table.name, schema=model_table.schema):
                continue
            have = {c["name"] for c in inspector.get_columns(model_table.name, model_table.schema)}
            for name in (c.name for c in model_table.columns if c.name.endswith("_ct")):
                if name not in have:
                    continue
                raw = column(name, LargeBinary)
                source = table(model_table.name, raw, schema=model_table.schema)
                row = conn.execute(
                    select(raw).select_from(source).where(raw.is_not(None)).limit(1)
                ).first()
                if row is not None and isinstance(row[0], bytes | memoryview):
                    found.append(bytes(row[0]))
    return found


def _reads(ring: KeyRing, blob: bytes) -> bool:
    """True when one master of `ring` opens `blob` (AES-GCM's tag rejects a wrong key)."""
    from finhive.db.encryption import DecryptionError, decrypt_field

    for version in ring.masters:
        try:
            decrypt_field(blob, ring.key_data(version))
        except DecryptionError:
            continue
        except UnicodeDecodeError:
            pass  # the tag verified; only the text decoding differs
        return True
    return False


_CANNOT_READ_ENGINE = (
    "The master key from {source} cannot read the ledger database.\n"
    "That database was encrypted with a different key. Nothing was written. Set "
    "FINHIVE_KEY_VERSION and FINHIVE_MASTER_KEY_V<n> to the key it was encrypted with."
)


def _verify_reads(
    ring: KeyRing, dbs: list[Path], source: str, engine: Engine | None = None
) -> KeyRing:
    """Refuse a key that cannot decrypt a database it is about to serve
    (Opus review of F-006, #3) -- at startup, not at the first decrypt. `engine`, when given, is
    the ledger itself (a server database has no file): it is read through SQLAlchemy."""
    from finhive_app.infrastructure.migrations.encrypt_existing_rows import (
        key_versions_in_file,
        sample_ciphertext,
    )

    for db in dbs:
        try:
            blob = sample_ciphertext(db)
            versions = key_versions_in_file(db)
        except sqlite3.DatabaseError as exc:
            raise KeyConfigurationError(f"{db} cannot be read as a database: {exc}") from exc
        # A rotation that was cut off leaves rows under two versions, and an older backup or
        # drive holds only one of them.
        if (blob is not None and not _reads(ring, blob)) or not versions <= set(ring.masters):
            raise KeyConfigurationError(
                f"The master key from {source} cannot read\n    {db}\n"
                "That database was encrypted with a different key. Nothing was "
                "written. Restore the key it was encrypted with (your backed-up "
                "master_key.key, or the FINHIVE_MASTER_KEY_V<n> you set), or point "
                "FINHIVE_DB_PATH at the database this key belongs to. If this is the "
                "synthetic demo ledger, start it over with demo-reset."
            )
    if engine is not None:
        blob = sample_ciphertext_in_engine(engine)
        if blob is not None and not _reads(ring, blob):
            raise KeyConfigurationError(_CANNOT_READ_ENGINE.format(source=source))
        # A server ledger in the middle of a key rotation holds rows under two versions: every
        # version a row names must still be loaded, not just the one the sample happened to use.
        # A file ledger is checked the same way above.
        if engine.dialect.name != "sqlite" and not key_versions_in_engine(engine) <= set(
            ring.masters
        ):
            raise KeyConfigurationError(_CANNOT_READ_ENGINE.format(source=source))
        # A table with no `key_version` column names no key: try the masters on its own values.
        if engine.dialect.name != "sqlite" and not all(
            _reads(ring, blob) for blob in unversioned_ciphertext_in_engine(engine)
        ):
            raise KeyConfigurationError(_CANNOT_READ_ENGINE.format(source=source))
    return ring


def check_key_reads(ring: KeyRing, dbs: Iterable[Path | str], source: str) -> KeyRing:
    """Refuse `ring` (`KeyConfigurationError`) if it cannot read a database in `dbs` that holds
    ciphertext. Lane W-ACCT: a restored key backup is checked before it is written."""
    return _verify_reads(ring, [Path(d) for d in dbs], source)


_HOSTED_KEY_HELP = (
    "The hosted service, and any server database, takes its master key from the environment "
    "and never makes one: set FINHIVE_KEY_VERSION and FINHIVE_MASTER_KEY_V<n> (base64 of 32 "
    "random bytes) from the secret store. A key made on the container's disk would be gone at "
    "the next start and could not read what it wrote."
)


def _announce_new_key(path: Path) -> None:
    from finhive_app.infrastructure.logging.logger import get_logger

    get_logger(__name__).warning("Created a new master encryption key")  # no path (rule 9)
    rule = "=" * 72
    print(
        f"\n{rule}\n"
        "  A new encryption key was created for FinHive:\n\n"
        f"      {path}\n\n"
        "  BACK THIS FILE UP NOW (USB drive or password manager), apart from\n"
        "  your database backups. Without it your encrypted ledger can never\n"
        "  be read again. The app reuses this key on every launch.\n"
        f"{rule}\n",
        file=sys.stderr,
    )


def load_or_create_keys(
    env: Mapping[str, str] | None = None,
    key_file: Path | str | None = None,
    db_paths: Iterable[Path | str] | None = None,
    engine: Engine | None = None,
    server: bool = False,
    location_file: Path | str | None = None,
) -> KeyRing:
    """The app's key ring: environment, else the owner's saved place, else key file, else a new
    key file.

    Once a place has been saved (`key_location.json`, lane KEY, Q212) the key is read from there
    and from nowhere else, and NO new key is ever made: a missing drive or a damaged location
    file is a `KeyStoreError`. `location_file` defaults to the data folder's when `key_file` is
    not given; a caller that names its own key file is not asking about the app's.

    `db_paths` are the databases this key will be used with (default: the
    app's `DB_PATH`). A new key is created only when none of them holds
    encrypted data; otherwise the person is told to restore their key.

    `engine` is the ledger itself, when it is a server database (Postgres) rather than a file:
    the loaded key must read its ciphertext too (STACK-FIX item 2). In hosted mode, with a
    non-SQLite `engine`, and with
    `server=True` (a tool that writes a server ledger from outside the service), the key comes
    from the environment alone: no key file is read and none is made, because a key minted on a
    container's disk is gone at the next start and cannot read what the old one wrote.

    Raises `KeyConfigurationError` when the key file holds a master the
    environment does not match (rows written under one would be unreadable
    under the other, so neither is picked silently), and when a loaded key
    cannot decrypt a database in `db_paths` (or the `engine`) that holds ciphertext.
    """
    from finhive_app import config
    from finhive_app.infrastructure.migrations.encrypt_existing_rows import (
        holds_encrypted_rows,
    )

    env = os.environ if env is None else env
    # C2 review S1: a server ledger (any non-SQLite engine) takes its key from the environment
    # whether or not this process is hosted: a key made beside it could not read its rows.
    on_server_ledger = engine is not None and engine.dialect.name != "sqlite"
    if (config.hosted_mode(env) or server or on_server_ledger) and not _key_vars(env):
        raise KeyConfigurationError(_HOSTED_KEY_HELP)
    path = Path(config.KEY_FILE if key_file is None else key_file)
    dbs = [Path(p) for p in ((config.DB_PATH,) if db_paths is None else db_paths)]
    if location_file is None and key_file is None:
        location_file = config.key_location_file()
    if location_file is not None and not _key_vars(env):
        # lazy: `key_custody` builds on this module
        from finhive_app.infrastructure.security import key_custody, key_location

        if key_location.is_saved(Path(location_file)):
            return key_custody.load_saved_key(
                Path(location_file), dbs=dbs, engine=engine, local_key_file=path
            )
        if key_location.was_lost(path):
            raise key_location.LocationUnreadableError
    if path.exists():
        # Q92: a key file that already exists (made by an older version, on an older Python, or
        # copied in) has the access list of its folder. Fix it on every launch, never delete it.
        _restrict_existing(path.parent, directory=True)
        _restrict_existing(path, directory=False)
    from_file = _read_key_file(path) if path.exists() else None
    env_vars = _key_vars(env)

    # Any FINHIVE_* key variable means "configured by environment": a master
    # without its version stays the hard error it always was, rather than
    # being skipped in favour of a new key file (review #4).
    if env_vars:
        if from_file is not None:
            file_masters = {
                k: v for k, v in _key_vars(from_file).items() if k.startswith(_MASTER_PREFIX)
            }
            clash = sorted(k for k, v in file_masters.items() if env_vars.get(k) != v)
            if clash:
                raise KeyConfigurationError(
                    f"There are two different master keys for {', '.join(clash)}: "
                    f"{path} holds one the environment does not match.\n\n"
                    "Data written under one cannot be read under the other, so the "
                    "app will not guess. Keep the one your ledger was encrypted with: "
                    "either remove the environment variables (setx / ops/.env.local) "
                    "or move the key file aside."
                )
        return _verify_reads(load_keys(env), dbs, "the environment", engine)

    if from_file is not None:
        try:
            ring = load_keys(_key_vars(from_file))
        except KeyConfigurationError as exc:
            first_line = str(exc).split("\n", 1)[0]
            raise KeyConfigurationError(
                f"The key file {path} is damaged: {first_line}\n\n"
                "Restore it from your backup. Do not delete it: a new key "
                "cannot read data the old one encrypted."
            ) from exc
        return _verify_reads(ring, dbs, str(path), engine)

    if key_file is None:  # a new key beside the older version's data would lock that data out
        from finhive_app.infrastructure.moved_data import MovedDataError, refuse_waiting_data

        try:
            refuse_waiting_data()
        except MovedDataError as exc:
            raise KeyConfigurationError(f"No key was created: {exc}.") from None
    # A run on another ledger (the demo) must not make a key beside the encrypted main one.
    guarded = dbs if key_file is not None else [*dbs, Path(config.DEFAULT_DB_PATH)]
    try:
        locked = [db for db in dict.fromkeys(guarded) if holds_encrypted_rows(db)]
    except sqlite3.DatabaseError as exc:
        raise KeyConfigurationError(
            f"No master key was found, and a database could not be checked for "
            f"encrypted data ({exc}), so no key was created."
        ) from exc
    if locked:
        listing = "\n".join(f"    {db}" for db in locked)
        raise KeyConfigurationError(
            "No master key was found, but this database already holds data "
            f"encrypted with one:\n{listing}\n\n"
            "A new key cannot read it, so none was created. Restore your key:\n"
            f"  - copy your backed-up key file to\n    {path}\n"
            "  - or set FINHIVE_KEY_VERSION and FINHIVE_MASTER_KEY_V1 as before.\n\n"
            "If this is the synthetic demo ledger, start it over instead:\n"
            "    ./run_local_mac.sh demo-reset      (macOS)\n"
            "    .\\run_local_windows.bat demo-reset (Windows)"
        )

    values, created = _create_key_file(path)
    if created:
        _announce_new_key(path)
    return load_keys(_key_vars(values))
