"""Alembic 0018 (Q207): `loans` becomes `securities`, and no row, cipher byte or name is lost.
SQLite, and Postgres when `FINHIVE_TEST_POSTGRES_URL` is set (the shared engine fixtures).
"""

from __future__ import annotations

import pytest
from loan_manager.infrastructure.alembic_migrations import (
    downgrade_to,
    pending_upgrade_on_server,
    upgrade_to_head,
)
from loan_manager.infrastructure.database.models import SecurityModel
from loan_manager.infrastructure.database.session import (
    RENAMED_TABLES,
    DatabaseSession,
    create_sqlite_engine,
    tables_waiting_for_rename,
)
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.security.key_provider import (
    key_versions_in_engine,
    sample_ciphertext_in_engine,
)
from loan_manager.infrastructure.seed import demo_seed
from loan_manager.infrastructure.seed.demo_fixture import DEMO_SECURITIES, FIXTURE_TODAY
from loan_manager.infrastructure.seed.demo_marker import holds_demo_marker
from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

BEFORE = "0017_deposits"


def _rows(engine, names) -> dict[str, list]:
    with engine.connect() as connection:
        return {
            name: [
                tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)
                for row in connection.execute(text(f"SELECT * FROM {name} ORDER BY 1"))  # noqa: S608
            ]
            for name in names
        }


def _indexes(engine, table) -> dict[str, tuple]:
    return {
        i["name"]: (tuple(i["column_names"]), bool(i["unique"]))
        for i in inspect(engine).get_indexes(table)
    }


@pytest.fixture
def old(in_memory_engine):
    """A seeded demo ledger as the version before the rename left it."""
    engine = in_memory_engine
    upgrade_to_head(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    assert demo_seed.seed(factory, today=FIXTURE_TODAY) == len(DEMO_SECURITIES)
    engine.fresh = {new: _indexes(engine, new) for new in RENAMED_TABLES.values()}
    downgrade_to(engine, BEFORE)
    return engine


def test_every_stored_byte_and_every_index_survives_the_rename(old):
    assert set(RENAMED_TABLES) <= set(inspect(old).get_table_names())
    before = _rows(old, RENAMED_TABLES)
    assert len(before["loans"]) == len(DEMO_SECURITIES)

    upgrade_to_head(old)

    tables = set(inspect(old).get_table_names())
    assert not tables & set(RENAMED_TABLES) and set(RENAMED_TABLES.values()) <= tables
    after = _rows(old, RENAMED_TABLES.values())
    assert after == {RENAMED_TABLES[name]: rows for name, rows in before.items()}
    assert {n: _indexes(old, n) for n in RENAMED_TABLES.values()} == old.fresh


def test_a_name_is_still_found_and_an_amount_still_opens(old):
    upgrade_to_head(old)

    want = DEMO_SECURITIES[0]
    with sessionmaker(bind=old)() as session:
        found = session.query(SecurityModel).filter_by(reference_id=want.ref).one()
        assert (found.borrower_name, found.amount) == (want.borrower_name, want.amount)
        by_name = SqlAlchemyUnitOfWork(session).securities.get_all_active(
            {"borrower_name": want.borrower_name}
        )
        assert want.ref in {str(row.reference_id) for row in by_name}


def test_the_demo_marker_is_read_before_and_after_the_upgrade(old):
    with sessionmaker(bind=old)() as session:
        assert holds_demo_marker(session)
    upgrade_to_head(old)
    with sessionmaker(bind=old)() as session:
        assert holds_demo_marker(session)


def test_the_key_check_reads_the_old_tables_before_the_upgrade(old):
    """The check runs before 0018. Blind to `loans`, it would let a wrong key start FinHive."""
    with old.begin() as connection:
        for name in inspect(connection).get_table_names():
            if name not in {*RENAMED_TABLES, "alembic_version"}:
                connection.execute(text(f"DELETE FROM {name}"))  # noqa: S608 - its own names
    assert sample_ciphertext_in_engine(old) is not None
    assert key_versions_in_engine(old) == {1}


def test_an_empty_new_table_beside_the_full_old_one_is_replaced(old):
    with old.begin() as connection:
        connection.execute(text("CREATE TABLE securities (id INTEGER)"))
    upgrade_to_head(old)
    assert len(_rows(old, ["securities"])["securities"]) == len(DEMO_SECURITIES)


def test_two_full_tables_are_refused_and_both_are_kept(old):
    with old.begin() as connection:
        connection.execute(text("CREATE TABLE securities (id INTEGER)"))
        connection.execute(text("INSERT INTO securities VALUES (1)"))
    before = _rows(old, ["loans", "securities"])
    with pytest.raises(RuntimeError, match="both loans and securities"):
        upgrade_to_head(old)
    assert _rows(old, ["loans", "securities"]) == before


def test_an_unstamped_old_ledger_on_a_server_is_not_called_brand_new(old):
    if old.dialect.name == "sqlite":
        pytest.skip("only a server refuses a pending upgrade")
    with old.begin() as connection:
        connection.execute(text("DROP TABLE alembic_version"))
    assert pending_upgrade_on_server(old) == ("base", "0018")


@pytest.mark.sqlite_only("start-up opens a ledger file")
def test_start_up_on_an_old_ledger_makes_no_empty_securities_table(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    engine = create_sqlite_engine(path)
    upgrade_to_head(engine)  # makes the Alembic-only tables
    engine.dispose()
    monkeypatch.setattr(DatabaseSession, "_engine", None)
    monkeypatch.setattr(DatabaseSession, "_SessionLocal", None)
    DatabaseSession.initialize(path)
    engine = DatabaseSession.get_engine()
    assert demo_seed.seed(DatabaseSession._SessionLocal, today=FIXTURE_TODAY)
    downgrade_to(engine, BEFORE)
    engine.dispose()

    DatabaseSession.initialize(path)  # the new version starts on the old ledger

    engine = DatabaseSession.get_engine()
    try:
        assert tables_waiting_for_rename(engine) == set(RENAMED_TABLES.values())
        assert not set(RENAMED_TABLES.values()) & set(inspect(engine).get_table_names())
        upgrade_to_head(engine)
        assert tables_waiting_for_rename(engine) == set()
        assert len(_rows(engine, ["securities"])["securities"]) == len(DEMO_SECURITIES)
    finally:
        engine.dispose()
