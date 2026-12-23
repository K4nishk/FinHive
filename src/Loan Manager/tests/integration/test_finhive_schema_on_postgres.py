"""T8 (H-Q33): on Postgres every FinHive table lives in schema `finhive`, never in `public`.

Supabase publishes the `public` schema through its Data API; a FinHive schema it does not expose
is the first wall (the second is row-level security, `test_rls_on_postgres.py`). Each test gets a
database of its own on the server `FINHIVE_TEST_POSTGRES_URL` names, and skips when it is unset.
"""

from __future__ import annotations

from collections.abc import Iterator

import loan_manager.infrastructure.auth.models  # noqa: F401 - registers memberships, refresh_tokens
import pytest
from loan_manager.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from loan_manager.infrastructure.database.database_url import create_database_engine
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.schema import FINHIVE_SCHEMA, ensure_schema
from loan_manager.infrastructure.database.session import ALEMBIC_ONLY_TABLES
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

from tests import postgres_support as pg


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        engine = create_database_engine(url)
        try:
            yield engine
        finally:
            engine.dispose()


def build_like_the_app(engine: Engine) -> None:
    ensure_schema(engine)
    Base.metadata.create_all(
        engine,
        tables=[t for t in Base.metadata.sorted_tables if t.name not in ALEMBIC_ONLY_TABLES],
    )
    upgrade_to_head(engine)


def tables_by_schema(engine: Engine) -> dict[str, set[str]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT table_schema, table_name FROM information_schema.tables"
                " WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
                " AND table_type = 'BASE TABLE'"
            )
        ).all()
    found: dict[str, set[str]] = {}
    for schema, name in rows:
        found.setdefault(schema, set()).add(name)
    return found


def test_the_schema_is_named_finhive() -> None:
    assert FINHIVE_SCHEMA == "finhive"


def test_public_holds_no_finhive_table_after_upgrade_head(pg_engine: Engine) -> None:
    build_like_the_app(pg_engine)
    assert tables_by_schema(pg_engine).get("public", set()) == set()


def test_every_finhive_table_and_the_version_table_is_in_the_finhive_schema(
    pg_engine: Engine,
) -> None:
    build_like_the_app(pg_engine)
    found = tables_by_schema(pg_engine)
    assert set(found) == {"finhive"}
    expected = {t.name for t in Base.metadata.sorted_tables} | {"alembic_version"}
    assert expected <= found["finhive"]


def test_the_connection_searches_the_finhive_schema_only(pg_engine: Engine) -> None:
    with pg_engine.connect() as conn:
        assert conn.execute(text("SHOW search_path")).scalar() == "finhive"


def test_the_search_path_survives_a_rollback_and_a_new_pooled_connection(
    pg_engine: Engine,
) -> None:
    ensure_schema(pg_engine)
    with pg_engine.connect() as conn:
        conn.execute(text("SELECT 1"))
        conn.rollback()
    pg_engine.dispose()
    with pg_engine.connect() as conn:
        assert conn.execute(text("SHOW search_path")).scalar() == "finhive"


def test_the_migrations_go_down_and_up_again_in_the_finhive_schema(pg_engine: Engine) -> None:
    build_like_the_app(pg_engine)
    downgrade_to(pg_engine, "base")
    upgrade_to_head(pg_engine)
    found = tables_by_schema(pg_engine)
    assert set(found) == {"finhive"}
    assert "alembic_version" in found["finhive"]


def test_a_server_that_has_no_finhive_schema_refuses_to_build_in_public(
    pg_engine: Engine,
) -> None:
    with pytest.raises(Exception):  # noqa: B017, PT011 - the driver's error class is not ours
        Base.metadata.create_all(pg_engine)
    assert tables_by_schema(pg_engine).get("public", set()) == set()


def test_the_inspector_sees_the_finhive_tables_without_a_schema_argument(
    pg_engine: Engine,
) -> None:
    build_like_the_app(pg_engine)
    assert "securities" in inspect(pg_engine).get_table_names()


def test_sqlite_has_no_schema_and_the_upgrade_is_unchanged(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
    try:
        Base.metadata.create_all(engine)
        upgrade_to_head(engine)
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA database_list")).all()[0][1] == "main"
        assert "alembic_version" in inspect(engine).get_table_names()
        assert FINHIVE_SCHEMA not in inspect(engine).get_schema_names()
    finally:
        engine.dispose()
