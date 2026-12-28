"""Rotating the master key of a Postgres ledger (lane KEYROT items 1 and 2, H-Q31).

Each test gets a database of its own on the server that `FINHIVE_TEST_POSTGRES_URL` names and
skips when it is unset. The ledger is written under key version 1; the environment then holds
both keys and `FINHIVE_KEY_VERSION=2`, as the Cloud Run job gets them. The keys here are made
up for these tests (they open nothing real).
"""

from __future__ import annotations

import base64
import threading
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from finhive_app import config
from finhive_app.infrastructure.alembic_migrations import SERVER_UPGRADE_LOCK_KEY
from finhive_app.infrastructure.database import database_url
from finhive_app.infrastructure.database.models import Base, HostedBase, SecurityModel
from finhive_app.infrastructure.database.schema import ensure_schema
from finhive_app.infrastructure.security import key_rotation
from finhive_app.infrastructure.security.key_provider import set_active_key_ring
from finhive_app.tools import rotate_server_key
from sqlalchemy import LargeBinary, column, event, select, table, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session

from finhive.db.blind_index import compute_blind_index
from finhive.db.encryption import DecryptionError, decrypt_field
from finhive.db.keys import KeyRing
from tests import postgres_support as pg
from tests.unit.infrastructure.test_key_rotation import EXPECTED, NAMES, _write_rows

OLD_MASTER = b"\x51" * 32
NEW_MASTER = b"\x52" * 32
OLD_RING = KeyRing(current_version=1, masters={1: OLD_MASTER})
NEW_ONLY = KeyRing(current_version=2, masters={2: NEW_MASTER})
BOTH = KeyRing(current_version=2, masters={1: OLD_MASTER, 2: NEW_MASTER})
B64_OLD = base64.b64encode(OLD_MASTER).decode()
B64_NEW = base64.b64encode(NEW_MASTER).decode()
TABLES = (
    "securities", "security_history", "reports", "report_records", "agent_turns", "person_pans",
    "pan_events", "report_setups",
)


@dataclass
class Ledger:
    url: URL
    engine: Engine


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[Ledger]:
    """A fresh Postgres ledger written under key 1, and the environment of the rotation job:
    both keys mapped, `FINHIVE_KEY_VERSION=2`."""
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        engine = database_url.create_database_engine(url)
        ensure_schema(engine)
        Base.metadata.create_all(engine)
        HostedBase.metadata.create_all(engine)  # 0015 (lane KEYDUE): a ledger at the head has it
        set_active_key_ring(OLD_RING)
        _write_rows(engine)
        monkeypatch.setenv(config.DATABASE_URL_ENV, url.render_as_string(hide_password=False))
        monkeypatch.setenv("FINHIVE_KEY_VERSION", "2")
        monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", B64_OLD)
        monkeypatch.setenv("FINHIVE_MASTER_KEY_V2", B64_NEW)
        try:
            yield Ledger(url, engine)
        finally:
            engine.dispose()


def _cells(engine: Engine) -> list[tuple[str, str, bytes, int | None, bytes | None]]:
    """(table, column base, blob, key_version or None, blind index or None) for every encrypted
    cell, read as plain bytes through the ORM's own metadata (no key is used to read them)."""
    out = []
    with engine.connect() as conn:
        for model_table in Base.metadata.sorted_tables:
            sealed = [c.name for c in model_table.columns if c.name.endswith("_ct")]
            for name in sealed:
                base = name[: -len("_ct")]
                cols = [column(name, LargeBinary)]
                has_version = "key_version" in model_table.columns
                has_index = f"{base}_bidx" in model_table.columns
                if has_version:
                    cols.append(column("key_version"))
                if has_index:
                    cols.append(column(f"{base}_bidx", LargeBinary))
                source = table(model_table.name, *cols)
                for row in conn.execute(select(*cols).select_from(source)).all():
                    if row[0] is None:
                        continue
                    version = row[1] if has_version else None
                    index = row[-1] if has_index else None
                    out.append((model_table.name, base, bytes(row[0]), version,
                                None if index is None else bytes(index)))
    return out


def _assert_all_under(engine: Engine, version: int, ring: KeyRing) -> None:
    cells = _cells(engine)
    assert {t for t, *_ in cells} == set(TABLES)
    for tbl, base, blob, row_version, index in cells:
        plain = decrypt_field(blob, ring.key_data(version))  # raises if under another key
        for other in (v for v in ring.masters if v != version):
            with pytest.raises(DecryptionError):
                decrypt_field(blob, ring.key_data(other))
        if row_version is not None:
            assert row_version == version, (tbl, base)
        if index is not None:
            assert index == compute_blind_index(plain, ring.key_index(version), column=base)


def _run(capsys, *flags: str) -> tuple[int, str, str]:
    code = rotate_server_key.main(list(flags))
    out = capsys.readouterr()
    return code, out.out, out.err


def _nothing_secret(text_: str) -> None:
    for secret in (B64_OLD, B64_NEW, *NAMES, "asha", "150000"):
        assert secret not in text_


# ---- item 1: the command --------------------------------------------------------------------


def test_every_value_and_index_is_readable_only_with_the_new_key_after_the_run(
    ledger: Ledger, capsys
) -> None:
    _assert_all_under(ledger.engine, 1, BOTH)  # before: only the old key reads
    code, out, err = _run(capsys, "--backup-confirmed")
    assert code == 0, err
    _assert_all_under(ledger.engine, 2, BOTH)
    set_active_key_ring(NEW_ONLY)  # the old key is gone: the ORM still reads every value
    with Session(ledger.engine) as s:
        assert s.query(SecurityModel).one().borrower_name == NAMES[0]
        by_new_index = compute_blind_index(NAMES[0], NEW_ONLY.key_index(), column="borrower_name")
        found = s.query(SecurityModel).filter(SecurityModel.borrower_name_bidx == by_new_index)
        assert found.count() == 1  # a lookup by name, as the filters do, finds the security
    assert EXPECTED[0] == NAMES[0]


def test_the_rows_that_moved_are_in_schema_finhive_and_public_holds_none(
    ledger: Ledger, capsys
) -> None:
    assert _run(capsys, "--backup-confirmed")[0] == 0
    with ledger.engine.connect() as conn:
        public = conn.execute(
            text("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
        ).scalar()
        securities = conn.execute(
            text("SELECT count(*) FROM information_schema.tables"
                 " WHERE table_schema = 'finhive' AND table_name = 'securities'")
        ).scalar()
    assert (public, securities) == (0, 1)


def test_it_prints_counts_and_a_version_only(ledger: Ledger, capsys) -> None:
    code, out, err = _run(capsys, "--backup-confirmed")
    assert code == 0
    # one row in each of 5 tables; then (lane KEYDUE, Q199) the next due date, one line
    first, due = out.strip().splitlines()
    assert first == "8 rows re-encrypted under key version 2"
    assert due.startswith("next rotation due 20")
    assert err == ""
    _nothing_secret(out + err)


def test_a_second_run_finds_nothing_left_and_changes_nothing(ledger: Ledger, capsys) -> None:
    assert _run(capsys, "--backup-confirmed")[0] == 0
    before = _cells(ledger.engine)
    code, out, _ = _run(capsys, "--backup-confirmed")
    assert code == 0 and out.strip() == "0 rows re-encrypted under key version 2"
    assert _cells(ledger.engine) == before  # not one blob was rewritten


def test_a_failure_part_way_leaves_every_row_on_the_old_key(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    real = key_rotation.encrypt_field
    calls: list[int] = []

    def fail_on_the_sixth(plain, key):
        calls.append(1)
        if len(calls) == 6:  # part way: earlier rows were already rewritten in the transaction
            raise OSError("host=secret-host password=hunter2")
        return real(plain, key)

    monkeypatch.setattr(key_rotation, "encrypt_field", fail_on_the_sixth)
    code, out, err = _run(capsys, "--backup-confirmed")
    assert code == 1 and len(calls) >= 6
    assert "Nothing was changed" in err
    assert "secret-host" not in err and "hunter2" not in err  # the type goes out, never the text
    _assert_all_under(ledger.engine, 1, BOTH)  # every cell, every index and every version


def test_a_value_no_loaded_key_reads_stops_the_run_and_changes_nothing(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The ledger is under key 1, but the job was given keys 2 and 3 only."""
    monkeypatch.delenv("FINHIVE_MASTER_KEY_V1")
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "3")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V3", base64.b64encode(b"\x53" * 32).decode())
    before = _cells(ledger.engine)
    code, out, err = _run(capsys, "--backup-confirmed")
    assert code == 1 and "could not be read" in err
    assert _cells(ledger.engine) == before
    _nothing_secret(out + err)


def test_without_the_backup_flag_it_refuses_and_changes_nothing(ledger: Ledger, capsys) -> None:
    before = _cells(ledger.engine)
    code, out, err = _run(capsys)
    assert code == 1 and "A6" in err and "--backup-confirmed" in err
    assert _cells(ledger.engine) == before
    _nothing_secret(out + err)


def test_without_the_old_key_it_refuses_and_changes_nothing(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.delenv("FINHIVE_MASTER_KEY_V1")
    before = _cells(ledger.engine)
    code, out, err = _run(capsys, "--backup-confirmed")
    assert code == 1 and "Map the old key" in err
    assert _cells(ledger.engine) == before
    _nothing_secret(out + err)


def test_a_new_key_that_is_not_the_current_version_is_refused(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")  # the ring would "rotate" back to the old key
    before = _cells(ledger.engine)
    code, out, err = _run(capsys, "--backup-confirmed")
    assert code == 1 and "does not name the newest key" in err
    assert _cells(ledger.engine) == before
    _nothing_secret(out + err)


def test_it_waits_for_the_upgrade_lock_and_changes_nothing_while_another_holds_it(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from finhive_app.infrastructure import alembic_migrations

    monkeypatch.setattr(alembic_migrations, "UPGRADE_LOCK_WAIT_SECONDS", 0.3)
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:  # another process: the upgrade command, say, on a connection of its own
        other = database_url.create_database_engine(ledger.url)
        try:
            with other.connect() as conn:
                conn.execute(select(text(f"pg_advisory_lock({SERVER_UPGRADE_LOCK_KEY})")))
                holding.set()
                release.wait(10)
        finally:
            other.dispose()

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert holding.wait(10)
        before = _cells(ledger.engine)
        code, out, err = _run(capsys, "--backup-confirmed")
        assert code == 1 and "another process" in err
        assert _cells(ledger.engine) == before
    finally:
        release.set()
        thread.join()


def test_the_rows_are_locked_while_they_are_read_so_an_old_key_writer_cannot_slip_in(
    ledger: Ledger, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    # The command opens its own engine: wrap the factory it calls to see its statements.
    seen: list[str] = []
    real = database_url.create_database_engine

    def watched(url):
        engine = real(url)

        @event.listens_for(engine, "before_cursor_execute")
        def record(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
            seen.append(statement)

        return engine

    monkeypatch.setattr(database_url, "create_database_engine", watched)
    assert _run(capsys, "--backup-confirmed")[0] == 0
    selects = [s for s in seen if s.lstrip().upper().startswith("SELECT") and "_ct" in s]
    assert selects and all("FOR UPDATE" in s for s in selects)
