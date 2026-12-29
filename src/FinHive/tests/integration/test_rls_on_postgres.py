"""T8 (H-Q33): row-level security on every FinHive table, and a check that fails if one is off.

RLS with no policy denies every row to a role that is not the table's owner; the app connects as
the owner, whom RLS does not restrict unless the table is also FORCEd. Each test gets a database
of its own on the server `FINHIVE_TEST_POSTGRES_URL` names, and skips when it is unset.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import finhive_app.infrastructure.auth.models  # noqa: F401 - registers memberships, refresh_tokens
import pytest
from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from finhive_app.infrastructure.database import row_security
from finhive_app.infrastructure.database.database_url import create_database_engine
from finhive_app.infrastructure.database.models import Base
from finhive_app.infrastructure.database.schema import ensure_schema
from finhive_app.infrastructure.database.session import ALEMBIC_ONLY_TABLES
from finhive_app.tools import check_rls
from sqlalchemy import text
from sqlalchemy.engine import Engine

from tests import postgres_support as pg


@pytest.fixture
def pg_url() -> Iterator:
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        yield url


@pytest.fixture
def pg_engine(pg_url) -> Iterator[Engine]:
    engine = create_database_engine(pg_url)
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


def rls_flags(engine: Engine) -> dict[str, tuple[bool, bool]]:
    """table -> (relrowsecurity, relforcerowsecurity) for every table in schema finhive."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c"
                " JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'finhive' AND c.relkind = 'r'"
            )
        ).all()
    return {name: (bool(on), bool(forced)) for name, on, forced in rows}


def test_every_table_in_finhive_has_row_level_security_after_upgrade_head(
    pg_engine: Engine,
) -> None:
    build_like_the_app(pg_engine)
    flags = rls_flags(pg_engine)
    assert "securities" in flags and "alembic_version" in flags
    assert [name for name, (on, _) in flags.items() if not on] == []


def test_no_table_is_forced_so_the_owner_the_app_connects_as_is_not_restricted(
    pg_engine: Engine,
) -> None:
    build_like_the_app(pg_engine)
    assert [name for name, (_, forced) in rls_flags(pg_engine).items() if forced] == []


def test_the_check_names_a_table_whose_rls_is_off(pg_engine: Engine) -> None:
    build_like_the_app(pg_engine)
    assert check_rls.findings(pg_engine) == []
    with pg_engine.begin() as conn:
        conn.execute(text("ALTER TABLE finhive.securities DISABLE ROW LEVEL SECURITY"))
    assert check_rls.findings(pg_engine) == ["finhive.securities: row-level security is OFF"]


def test_the_check_names_a_policy_or_a_view_that_opens_a_table_with_rls_on(
    pg_engine: Engine,
) -> None:
    """FinHive has no policy and no view. A policy made in the Supabase dashboard lets a Data API
    role in, and a view reads as its owner, whom RLS does not restrict."""
    build_like_the_app(pg_engine)
    with pg_engine.begin() as conn:
        conn.execute(text("CREATE POLICY open_it ON finhive.securities USING (true)"))
        conn.execute(text("CREATE VIEW finhive.peek AS SELECT * FROM finhive.memberships"))
    assert check_rls.findings(pg_engine) == [
        "finhive.securities: has a row-level security policy (FinHive makes none)",
        "finhive.peek: a view, which row-level security does not cover",
    ]


def test_the_check_command_exits_1_when_a_table_has_rls_off_and_0_when_all_are_on(
    pg_engine: Engine, pg_url, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"FINHIVE_DATABASE_URL": pg_url.render_as_string(hide_password=False)}
    build_like_the_app(pg_engine)
    assert check_rls.main([], env) == 0
    with pg_engine.begin() as conn:
        conn.execute(text("ALTER TABLE finhive.memberships DISABLE ROW LEVEL SECURITY"))
    capsys.readouterr()
    assert check_rls.main([], env) == 1
    out = capsys.readouterr().out
    assert "finhive.memberships" in out
    assert pg_url.render_as_string(hide_password=False) not in out


def test_the_check_fails_on_a_schema_with_no_table(pg_engine: Engine) -> None:
    ensure_schema(pg_engine)
    assert len(check_rls.findings(pg_engine)) == 1


def test_the_check_fails_on_a_finhive_table_in_public(pg_engine: Engine) -> None:
    build_like_the_app(pg_engine)
    with pg_engine.begin() as conn:
        conn.execute(text("CREATE TABLE public.securities (id integer)"))
    assert check_rls.findings(pg_engine) == [
        "public.securities: a FinHive table is in the public schema"
    ]


def test_the_downgrade_turns_rls_off_and_the_upgrade_turns_it_on_again(
    pg_engine: Engine,
) -> None:
    build_like_the_app(pg_engine)
    downgrade_to(pg_engine, "0012_report_record_original_rates")
    assert {on for on, _ in rls_flags(pg_engine).values()} == {False}
    upgrade_to_head(pg_engine)
    assert {on for on, _ in rls_flags(pg_engine).values()} == {True}


def test_the_owner_still_reads_and_other_roles_see_no_row(pg_engine: Engine) -> None:
    """RLS with no policy: the owner is not restricted (the app's role), a role that is not the
    owner sees nothing. `SET ROLE` from the server's superuser stands in for a Supabase role."""
    tag = secrets.token_hex(4)
    owner, reader = f"finhive_rls_owner_{tag}", f"finhive_rls_reader_{tag}"
    build_like_the_app(pg_engine)
    try:
        with pg_engine.begin() as conn:
            conn.execute(text(f"CREATE ROLE {owner} NOLOGIN"))
            conn.execute(text(f"CREATE ROLE {reader} NOLOGIN"))
            conn.execute(text("CREATE TABLE finhive.rls_probe (id integer)"))
            conn.execute(text("INSERT INTO finhive.rls_probe VALUES (1)"))
            row_security.enable_row_level_security(conn)
            conn.execute(text(f"ALTER TABLE finhive.rls_probe OWNER TO {owner}"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA finhive TO {owner}, {reader}"))
            conn.execute(text(f"GRANT SELECT ON finhive.rls_probe TO {reader}"))
        counts = {}
        for role in (owner, reader):
            with pg_engine.begin() as conn:
                conn.execute(text(f"SET LOCAL ROLE {role}"))
                counts[role] = conn.execute(text("SELECT count(*) FROM finhive.rls_probe")).scalar()
        assert counts == {owner: 1, reader: 0}
    finally:
        with pg_engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS finhive.rls_probe"))
            conn.execute(text(f"DROP OWNED BY {owner}, {reader}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {owner}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {reader}"))


def test_sqlite_has_no_rls_and_the_check_passes(tmp_path) -> None:
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
    try:
        assert row_security.tables_without_rls(engine) == []
        assert check_rls.findings(engine) == []
    finally:
        engine.dispose()
