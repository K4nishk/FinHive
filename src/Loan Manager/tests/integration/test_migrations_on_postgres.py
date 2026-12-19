"""The ledger's migrations on Postgres (lane PG, slice 2).

The ledger is built as the app builds it: `Base.metadata.create_all` for the older tables, then
Alembic 0001..head. Each test gets a database of its own on the server that
`FINHIVE_TEST_POSTGRES_URL` names, and skips when it is unset.
"""

from __future__ import annotations

from collections.abc import Iterator

import loan_manager.infrastructure.auth.models  # noqa: F401 - registers memberships, refresh_tokens
import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from loan_manager.infrastructure.alembic_migrations import (
    downgrade_to,
    upgrade_to,
    upgrade_to_head,
)
from loan_manager.infrastructure.database.database_url import create_database_engine
from loan_manager.infrastructure.database.models import Base, HostedBase, SpendBase
from loan_manager.infrastructure.database.schema import ensure_schema
from loan_manager.infrastructure.database.session import ALEMBIC_ONLY_TABLES
from sqlalchemy import inspect
from sqlalchemy.engine import Engine

from tests import postgres_support as pg

FIRST_REVISION = "0001_memberships"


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


def _build_like_the_app(engine: Engine) -> None:
    ensure_schema(engine)  # T8: tables live in schema `finhive`
    Base.metadata.create_all(
        engine,
        tables=[t for t in Base.metadata.sorted_tables if t.name not in ALEMBIC_ONLY_TABLES],
    )
    upgrade_to_head(engine)


def _head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from loan_manager.infrastructure.alembic_migrations import SCRIPT_LOCATION

    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    return ScriptDirectory.from_config(cfg).get_current_head()


def _revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def test_the_migrations_go_up_on_an_empty_postgres(pg_engine: Engine) -> None:
    _build_like_the_app(pg_engine)
    assert _revision(pg_engine) == _head()


def test_the_migrations_go_up_down_and_up_again_on_postgres(pg_engine: Engine) -> None:
    _build_like_the_app(pg_engine)
    downgrade_to(pg_engine, "base")
    assert _revision(pg_engine) is None
    upgrade_to_head(pg_engine)
    assert _revision(pg_engine) == _head()


def test_the_postgres_schema_matches_the_models(pg_engine: Engine) -> None:
    _build_like_the_app(pg_engine)
    with pg_engine.connect() as conn:
        diffs = compare_metadata(
            # `spend_ledger` (0014) sits on its own declarative base, as in the spend file; so does
            # `hosted_key_state` (0015)
            MigrationContext.configure(conn, opts={"compare_type": True}),
            [Base.metadata, SpendBase.metadata, HostedBase.metadata],
        )
    missing = [t.name for t in Base.metadata.sorted_tables]
    present = set(inspect(pg_engine).get_table_names())
    assert [name for name in missing if name not in present] == []
    assert diffs == []


def test_the_version_column_holds_the_longest_revision_id(pg_engine: Engine) -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from loan_manager.infrastructure.alembic_migrations import SCRIPT_LOCATION

    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    longest = max(len(rev.revision) for rev in ScriptDirectory.from_config(cfg).walk_revisions())
    upgrade_to(pg_engine, FIRST_REVISION)  # a short id: the table exists before any long one
    width = next(
        c["type"].length
        for c in inspect(pg_engine).get_columns("alembic_version")
        if c["name"] == "version_num"
    )
    assert width >= longest


def test_a_second_upgrader_waits_for_the_upgrade_lock_on_postgres(pg_engine: Engine) -> None:
    import threading

    from loan_manager.infrastructure.alembic_migrations import (
        LedgerUpgradeBusyError,
        ledger_upgrade_lock,
    )

    other = create_database_engine(pg_engine.url)
    outcome: list[str] = []

    def second_process() -> None:
        try:
            with ledger_upgrade_lock(other, wait_seconds=0.3):
                outcome.append("got the lock")
        except LedgerUpgradeBusyError:
            outcome.append("busy")

    try:
        with ledger_upgrade_lock(pg_engine):
            worker = threading.Thread(target=second_process)
            worker.start()
            worker.join(10)
        after = threading.Thread(target=second_process)
        after.start()
        after.join(10)
    finally:
        other.dispose()
    assert outcome == ["busy", "got the lock"]


def test_a_postgres_ledger_writes_no_upgrade_lock_file(
    pg_engine: Engine, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loan_manager.infrastructure.alembic_migrations import ledger_upgrade_lock

    monkeypatch.chdir(tmp_path)
    with ledger_upgrade_lock(pg_engine):
        pass
    assert list(tmp_path.iterdir()) == []


def _finhive_rls(engine: Engine, table: str) -> bool:
    from sqlalchemy import text

    with engine.connect() as conn:
        return bool(
            conn.execute(
                text(
                    "SELECT c.relrowsecurity FROM pg_class c JOIN pg_namespace n"
                    " ON n.oid = c.relnamespace WHERE c.relname = :t AND n.nspname = 'finhive'"
                ),
                {"t": table},
            ).scalar_one()
        )


def test_0016_makes_the_per_person_table_with_rls_on_and_the_downgrade_drops_it(
    pg_engine: Engine,
) -> None:
    """Q204: the table that counts each person's calls a day. It has row-level security on, an
    index for the one query, and the spend table the desktop shares is not touched."""
    _build_like_the_app(pg_engine)
    assert "ask_usage" in inspect(pg_engine).get_table_names()
    assert _finhive_rls(pg_engine, "ask_usage") is True
    assert {c["name"] for c in inspect(pg_engine).get_columns("ask_usage")} == {
        "id", "asked_by", "created_at"
    }
    assert [i["column_names"] for i in inspect(pg_engine).get_indexes("ask_usage")] == [
        ["asked_by", "created_at"]
    ]
    assert {c["name"] for c in inspect(pg_engine).get_columns("spend_ledger")} == {
        "id", "turn_id", "created_at", "reserved_usd", "settled_usd"
    }

    downgrade_to(pg_engine, "0015_hosted_key_state")
    assert "ask_usage" not in inspect(pg_engine).get_table_names()
    assert "spend_ledger" in inspect(pg_engine).get_table_names()  # 0014 is kept
    upgrade_to_head(pg_engine)
    assert _finhive_rls(pg_engine, "ask_usage") is True
