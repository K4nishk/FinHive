"""Alembic 0022: a temporary password and "signed out since" on a membership (Q230)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from finhive_app.infrastructure.database.database_url import create_database_engine
from finhive_app.infrastructure.database.schema import ensure_schema
from finhive_app.infrastructure.database.session import create_sqlite_engine
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from tests import postgres_support as pg

NEW = {"must_change_password", "signed_in_after"}


@pytest.fixture(params=["sqlite", "postgres"])
def engine(request, tmp_path) -> Iterator[Engine]:
    if request.param == "sqlite":
        engine = create_sqlite_engine(tmp_path / "ledger.db")
        yield engine
        engine.dispose()
        return
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        engine = create_database_engine(url)
        ensure_schema(engine)
        try:
            yield engine
        finally:
            engine.dispose()


def _create_older_tables(engine: Engine) -> None:
    from finhive_app.infrastructure.database.models import Base
    from finhive_app.infrastructure.database.session import ALEMBIC_ONLY_TABLES

    Base.metadata.create_all(
        engine,
        tables=[t for t in Base.metadata.sorted_tables if t.name not in ALEMBIC_ONLY_TABLES],
    )


def _columns(engine: Engine) -> dict[str, dict]:
    return {c["name"]: c for c in inspect(engine).get_columns("memberships")}


def test_a_member_is_kept_both_ways_and_the_upgrade_can_run_twice(engine):
    _create_older_tables(engine)
    upgrade_to_head(engine)
    downgrade_to(engine, "0021_pan_event_names")
    assert not NEW & set(_columns(engine))
    with engine.begin() as c:
        c.execute(text(
            "INSERT INTO memberships "
            "(user_id, org_id, org_name, role, active, created_at, updated_at) VALUES "
            "('u', 'o', 'n', 'owner', true, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        ))
    upgrade_to_head(engine)
    upgrade_to_head(engine)
    columns = _columns(engine)
    assert columns["must_change_password"]["nullable"] is False
    assert columns["signed_in_after"]["nullable"] is True
    read = text("SELECT must_change_password, signed_in_after FROM memberships")
    with engine.begin() as c:
        flag, after = c.execute(read).one()
        assert not flag and after is None
        c.execute(text("UPDATE memberships SET signed_in_after = 4102444800"))  # past 2038
        assert c.execute(read).one()[1] == 4102444800
    downgrade_to(engine, "0021_pan_event_names")
    with engine.begin() as c:
        assert c.execute(text("SELECT user_id FROM memberships")).scalars().all() == ["u"]
