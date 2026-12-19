import base64
import os
import sys
import threading
from pathlib import Path

import loan_manager.config as _config
import loan_manager.infrastructure.database.session as _db_session_module
import loan_manager.infrastructure.logging.logger as _logger_module
import loan_manager.infrastructure.migrations.csv_to_sqlite as _csv_to_sqlite_module
import loan_manager.infrastructure.recovery.backup_service as _backup_service_module
import loan_manager.infrastructure.recovery.recovery_service as _recovery_service_module
import loan_manager.presentation.tabs.settings_tab as _settings_tab_module
import pytest
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.schema import ensure_schema
from loan_manager.infrastructure.database.session import configure_sqlite_transactions
from loan_manager.infrastructure.security.key_provider import set_active_key_ring
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests import postgres_support as _pg

# KCH-227 (ARB D-15): every test that writes a LoanModel/LoanHistoryModel/
# ReportRecordModel row now goes through an encrypted-column TypeDecorator,
# which raises KeyConfigurationError unless a key ring is active. In the
# real app that happens once, at startup, via Container.get_key_ring() --
# nothing in this test suite constructs a Container, so nothing would ever
# set it. This autouse fixture is the test-suite equivalent of that startup
# step: it gives every test a deterministic key ring so existing tests keep
# exercising real encrypt/decrypt round-trips transparently, and clears it
# afterwards so tests that assert the no-active-key failure mode
# (tests/unit/test_encrypted_types.py) can do so in isolation by overriding
# it locally.
try:
    from finhive.db.keys import KeyRing

    _TEST_KEY_RING = KeyRing(current_version=1, masters={1: b"\x42" * 32})
except ImportError:  # pragma: no cover - exercised only without finhive/cryptography
    _TEST_KEY_RING = None


@pytest.fixture(autouse=True)
def _active_test_key_ring():
    set_active_key_ring(_TEST_KEY_RING)
    yield
    set_active_key_ring(None)


# --- KCH-231 review 1, item 1c: never let this suite touch the real ledger ---
#
# A mutated `assert_seed_target` guard (see `infrastructure/seed/demo_seed.py`)
# was found, during this issue's own fail-first testing, to have written the
# REAL `src/Loan Manager/data/loans.db` -- the live ledger on any machine that
# has one. Two independent fixtures close that off: `_redirect_data_paths`
# makes it structurally hard (every data-path constant this suite can reach
# points at a throwaway `tmp_path` for the duration of each test), and
# `_guard_real_ledger_untouched` is the tripwire that fails the whole run
# loudly if the real file changes anyway -- a mutation, a new test, or a
# module not yet listed below.

_REAL_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_REAL_LEDGER_FILES = tuple(_REAL_DATA_DIR / f"loans.db{suffix}" for suffix in ("", "-wal", "-shm"))
# The tracked `data/settings.json` (KCH-231 fix cycle 2, item 3) is exactly
# the file `settings_tab.py`/`main.py` would silently overwrite through an
# unpatched `SETTINGS_FILE` -- same tripwire reasoning as the ledger files
# above, watched alongside them rather than in a fixture of its own.
_REAL_SETTINGS_FILE = _REAL_DATA_DIR / "settings.json"
# F-006: the app now creates its master key here on first launch. A test that
# reached the real path would mint a key a real ledger could end up using.
_REAL_KEY_FILE = _REAL_DATA_DIR / "encryption" / "master_key.key"
# The sign-in signing key (data/auth/): a lifespan or a Container that reached the real folder
# would mint one there.
_REAL_SIGNING_KEY = _REAL_DATA_DIR / "auth" / "signing.key"
_REAL_WATCHED_FILES = _REAL_LEDGER_FILES + (_REAL_SETTINGS_FILE, _REAL_KEY_FILE, _REAL_SIGNING_KEY)


# Q38: the spend files (both caps count there, one file per API key) live in a per-user folder
# outside the repo. A test that reached it would add to the owner's real count of calls and
# dollars, so the folder is watched like the ledger: the per-OS default, and the folder
# `FINHIVE_SPEND_DIR` names if the shell that runs the suite has set it. Taken BEFORE any
# fixture overrides the variable. A directory fingerprint is its files' (name, size, mtime).
def _real_spend_dirs() -> tuple[Path, ...]:
    from loan_manager.infrastructure.llm.spend_store import SPEND_DIR_ENV, default_spend_dir

    outer = {k: v for k, v in os.environ.items() if k != SPEND_DIR_ENV}
    dirs = [Path(default_spend_dir(platform=sys.platform, environ=outer, home=Path.home()))]
    named = (os.environ.get(SPEND_DIR_ENV) or "").strip()
    if named:
        dirs.append(Path(named).expanduser())
    return tuple(dirs)


_REAL_SPEND_DIRS = _real_spend_dirs()


def _live_opted_in() -> bool:
    """`FINHIVE_LIVE_TESTS=1`: the owner asked for live tests, which count in the key's real
    spend file (both caps). Without it a live test is skipped and the real folder stays watched."""
    return os.environ.get("FINHIVE_LIVE_TESTS") == "1"


def _live_test_keeps_the_real_spend_dir(node, environ) -> bool:
    """Only an `llm`-marked (live) test, and only with `FINHIVE_LIVE_TESTS=1`, is let out of
    the per-test spend folder. Every other test always gets its own."""
    return bool(node.get_closest_marker("llm")) and environ.get("FINHIVE_LIVE_TESTS") == "1"


def _spend_dir_fingerprint(directory: Path) -> tuple | None:
    if not directory.exists():
        return None
    entries = []
    for path in sorted(directory.rglob("*")):
        stat = path.stat()
        entries.append((str(path.relative_to(directory)), stat.st_size, stat.st_mtime_ns))
    return tuple(entries)


def _ledger_fingerprint() -> dict[str, tuple | None]:
    """(size, mtime_ns) per real watched file, or `None` if it does not
    exist; the listing of each real spend folder (Q38). Cheap enough to take
    twice a session without reading file contents.
    """
    fingerprint: dict[str, tuple | None] = {}
    for path in _REAL_WATCHED_FILES:
        if path.exists():
            stat = path.stat()
            fingerprint[str(path)] = (stat.st_size, stat.st_mtime_ns)
        else:
            fingerprint[str(path)] = None
    if not _live_opted_in():  # an opted-in live run spends on purpose, in the real spend file
        for directory in _REAL_SPEND_DIRS:
            fingerprint[str(directory)] = _spend_dir_fingerprint(directory)
    return fingerprint


_SNAPSHOT_BEFORE_COLLECTION: dict[str, tuple[int, int] | None] | None = None


def pytest_sessionstart(session):
    """Take the tripwire's first snapshot BEFORE collection. Collection imports every test
    module, and so the API; a module that opens the ledger or builds a Container at import
    time writes to the real data folder then, before any fixture has run. A snapshot taken in
    a session fixture (after collection) would miss it."""
    global _SNAPSHOT_BEFORE_COLLECTION
    _SNAPSHOT_BEFORE_COLLECTION = _ledger_fingerprint()


def _live_metrics_writers() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name == "metrics-writer" and t.is_alive()}


@pytest.fixture(autouse=True)
def _no_leaked_metrics_writers():
    """Fail any test that leaves a `metrics-writer` thread running. A writer is a daemon thread
    that commits to the ledger in the background; one that outlives its test can write on an
    engine that a later teardown disposes, which on Linux crashed the whole run with a
    segmentation fault (PR 109). The test must `close()` its store (or stop its Container)
    BEFORE it disposes the engine. Defined first so it is torn down last, after every other
    fixture has had its chance to close the store."""
    before = _live_metrics_writers()
    yield
    leaked = _live_metrics_writers() - before
    for thread in leaked:
        thread.join(0.5)  # a closed store's writer is already on its way out
    leaked = {t for t in leaked if t.is_alive()}
    assert not leaked, (
        f"{len(leaked)} metrics-writer thread(s) still running after the test: close() the "
        "SqlAlchemyMetricsStore (or the Container) before disposing the engine"
    )


@pytest.fixture(scope="session", autouse=True)
def _guard_real_ledger_untouched():
    """Session-wide tripwire around the ENTIRE test run: the real `data/loans.db` and its
    `-wal`/`-shm` sidecars, the tracked `data/settings.json`, the key file, the signing key and
    the real per-user spend folder (Q38) must come out exactly as they were BEFORE COLLECTION
    (`pytest_sessionstart`), or the run fails. An import-time write is caught too.
    """
    before = _SNAPSHOT_BEFORE_COLLECTION or _ledger_fingerprint()
    yield
    after = _ledger_fingerprint()
    changed = {path: (before[path], after[path]) for path in before if before[path] != after[path]}
    assert not changed, (
        f"a test wrote to a REAL watched file or folder (under {_REAL_DATA_DIR}, or a real "
        f"spend folder) -- this must never happen: {changed}"
    )


@pytest.fixture(autouse=True)
def _spend_dir_in_tmp(request, tmp_path, monkeypatch):
    """Q38: every test keeps its spend files in its own `tmp_path`, never in the per-user
    folder (`_guard_real_ledger_untouched` fails the run if one still gets there). The one
    exception: an `llm` (live) test that the owner opted in to with `FINHIVE_LIVE_TESTS=1`
    counts in the key's real spend file, with the app's own calls."""
    from loan_manager.infrastructure.llm.spend_store import SPEND_DIR_ENV

    if _live_test_keeps_the_real_spend_dir(request.node, os.environ):
        return
    monkeypatch.setenv(SPEND_DIR_ENV, str(tmp_path / "spend"))


@pytest.fixture(autouse=True)
def _redirect_data_paths(tmp_path, monkeypatch):
    """Redirect `DB_PATH`/`DEFAULT_DB_PATH` and the `DATA_DIR`-derived log,
    backup and export directories and `RECOVERY_FILE` to a per-test
    `tmp_path`, so nothing under this suite can create or write to the real
    `src/Loan Manager/data/` tree.

    Patching `loan_manager.config`'s own attributes is not enough: several
    modules did `from loan_manager.config import X` -- a BY-VALUE import
    that copies the object into that module's own namespace at import time.
    Reassigning `config.X` afterwards never reaches an already-bound name in
    one of those modules (this is exactly the bug `demo_seed.
    assert_seed_target` had -- see its docstring), so each such module is
    patched here too, directly, alongside `config` itself.
    """
    fake_data_dir = tmp_path / "data"
    fake_db_path = fake_data_dir / "loans.db"
    fake_log_dir = fake_data_dir / "logs"
    fake_log_file = fake_log_dir / "app.log"
    fake_backup_dir = fake_data_dir / "backups"
    fake_export_dir = fake_data_dir / "exports"
    fake_recovery_file = fake_data_dir / "approval_recovery.tmp"
    fake_settings_file = fake_data_dir / "settings.json"

    patches = (
        (
            _config,
            {
                "DATA_DIR": fake_data_dir,
                "DB_PATH": fake_db_path,
                "DEFAULT_DB_PATH": fake_db_path,
                "LOG_DIR": fake_log_dir,
                "LOG_FILE": fake_log_file,
                "BACKUP_DIR": fake_backup_dir,
                "EXPORT_DIR": fake_export_dir,
                "RECOVERY_FILE": fake_recovery_file,
                "SETTINGS_FILE": fake_settings_file,
                "KEY_FILE": fake_data_dir / "encryption" / "master_key.key",
            },
        ),
        (
            _db_session_module,
            {
                "DATA_DIR": fake_data_dir,
                "DB_PATH": fake_db_path,
                "LOG_DIR": fake_log_dir,
                "BACKUP_DIR": fake_backup_dir,
                "EXPORT_DIR": fake_export_dir,
            },
        ),
        (_backup_service_module, {"BACKUP_DIR": fake_backup_dir, "DB_PATH": fake_db_path}),
        (_recovery_service_module, {"RECOVERY_FILE": fake_recovery_file}),
        (_logger_module, {"LOG_DIR": fake_log_dir, "LOG_FILE": fake_log_file}),
        # `settings_tab.py` does `from loan_manager.config import
        # SETTINGS_FILE, DATA_DIR` at its OWN module load (a by-value import,
        # same trap as everything else in this fixture's docstring), so
        # patching `config.SETTINGS_FILE` alone never reaches its already-
        # bound name -- it must be patched here directly too (KCH-231 fix
        # cycle 2, item 3; `main.py`'s `_load_saved_theme`/
        # `_load_custom_colours` re-import `SETTINGS_FILE` from `config`
        # fresh on every call, so patching `config` alone already covers
        # them).
        (
            _settings_tab_module,
            {"SETTINGS_FILE": fake_settings_file, "DATA_DIR": fake_data_dir,
             "EXPORT_DIR": fake_export_dir},
        ),
        # `csv_to_sqlite.py` does `from loan_manager.config import DATA_DIR`
        # at its own module load too -- same reasoning.
        (_csv_to_sqlite_module, {"DATA_DIR": fake_data_dir}),
    )
    for module, attrs in patches:
        for attr, value in attrs.items():
            monkeypatch.setattr(module, attr, value)

    yield


# Lane PG: with FINHIVE_TEST_POSTGRES_URL set, the shared engine fixture runs on one throwaway
# Postgres database per session (tests/postgres_support.py), and `sqlite_only` tests are skipped
# with their reason. Unset: SQLite in memory, exactly as before.
def pytest_collection_modifyitems(config, items):
    postgres_on = _pg.server_url_for_tests() is not None
    for item in items:
        reason = _pg.sqlite_only_reason(list(item.iter_markers()), postgres_on)
        if reason is not None:
            item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture(scope="session")
def postgres_test_url():
    """The throwaway database's URL in a Postgres run, else None."""
    server = _pg.server_url_for_tests()
    if server is None:
        yield None
        return
    with _pg.throwaway_database(server) as url:
        yield url


@pytest.fixture(autouse=True)
def _app_ledger_on_postgres(postgres_test_url, monkeypatch):
    """In a Postgres run, the app's own ledger is the throwaway database, emptied before each
    test: `DatabaseSession.initialize()` and `initialize(config.DB_PATH)` both open it (with
    FINHIVE_DATABASE_URL set, as the hosted service would). Any other path stays a SQLite file
    (the demo seeder's, a test's own). Off: nothing changes."""
    if postgres_test_url is None:
        yield
        return
    from loan_manager.infrastructure.database.session import DatabaseSession

    _pg.reset_database(postgres_test_url)
    monkeypatch.setenv(_config.DATABASE_URL_ENV, postgres_test_url.render_as_string(False))
    # C2 review S1: a server ledger takes its master key from the environment only, hosted or
    # not, so a Postgres run gives the suite's own key (the one `_TEST_KEY_RING` holds) there.
    # A test that wants no key deletes these two itself.
    if "FINHIVE_KEY_VERSION" not in os.environ:
        monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
        monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(b"\x42" * 32).decode())
    real_initialize = DatabaseSession.initialize.__func__

    def initialize(cls, db_path=None):
        if db_path is not None and Path(db_path) == Path(_db_session_module.DB_PATH):
            db_path = None
        return real_initialize(cls, db_path)

    monkeypatch.setattr(DatabaseSession, "initialize", classmethod(initialize))
    yield
    engine = DatabaseSession.get_engine()
    if engine is not None and engine.dialect.name == "postgresql":
        engine.dispose()


def _shared_engine(postgres_url):
    if postgres_url is None:
        return configure_sqlite_transactions(
            create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        )
    from loan_manager.infrastructure.database.database_url import create_database_engine

    return create_database_engine(postgres_url)


@pytest.fixture(scope="function")
def in_memory_engine(postgres_test_url):
    engine = _shared_engine(postgres_test_url)
    ensure_schema(engine)  # Postgres: schema `finhive` (T8); SQLite: nothing
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture(scope="function")
def db_session(in_memory_engine):
    Session = sessionmaker(bind=in_memory_engine, expire_on_commit=False)
    session = Session()
    yield session
    session.close()
