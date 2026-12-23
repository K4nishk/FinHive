"""The Postgres test harness's own rules (lane PG, slice 1). No server is needed here."""

from __future__ import annotations

import pytest
from sqlalchemy.engine import Engine

from tests import postgres_support as pg


def test_without_the_setting_the_suites_stay_on_sqlite() -> None:
    assert pg.server_url_for_tests({}) is None


def test_the_server_url_for_tests_uses_the_pinned_driver() -> None:
    url = pg.server_url_for_tests({pg.TEST_POSTGRES_ENV: "postgresql://postgres@/postgres?host=/tmp/x"})
    assert url is not None and url.drivername == "postgresql+psycopg"


def test_a_name_the_harness_made_counts_as_throwaway() -> None:
    name = pg.throwaway_name()
    assert pg.assert_throwaway(name) == name


@pytest.mark.parametrize(
    "name", ["postgres", "finhive", "template1", "finhive_test_", "finhive_test_1_zz", None, ""]
)
def test_the_harness_refuses_to_touch_a_database_it_did_not_name(name) -> None:
    with pytest.raises(pg.NotAThrowawayDatabaseError):
        pg.assert_throwaway(name)


def test_a_sqlite_only_test_is_skipped_with_its_reason_in_a_postgres_run() -> None:
    marks = [pytest.mark.sqlite_only("copies the ledger file").mark]
    assert pg.sqlite_only_reason(marks, postgres_on=True) == "SQLite-only: copies the ledger file"


def test_a_sqlite_only_test_runs_on_sqlite() -> None:
    marks = [pytest.mark.sqlite_only("copies the ledger file").mark]
    assert pg.sqlite_only_reason(marks, postgres_on=False) is None


def test_the_shared_engine_fixture_is_sqlite_without_the_setting(
    in_memory_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    if pg.server_url_for_tests() is not None:
        pytest.skip("Postgres run: the fixture is meant to be Postgres here")
    assert in_memory_engine.dialect.name == "sqlite"


def test_the_shared_engine_fixture_is_postgres_with_the_setting(in_memory_engine: Engine) -> None:
    if pg.server_url_for_tests() is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    assert in_memory_engine.dialect.name == "postgresql"
    assert pg.assert_throwaway(in_memory_engine.url.database)


def test_the_row_snapshot_sees_a_write_on_either_database(in_memory_engine: Engine) -> None:
    from loan_manager.infrastructure.database.models import SecurityMetaModel
    from sqlalchemy.orm import Session

    before = pg.ledger_rows(in_memory_engine)
    with Session(in_memory_engine) as session:
        session.add(SecurityMetaModel(year_month="2026-12", last_order=7))
        session.commit()
    after = pg.ledger_rows(in_memory_engine)
    assert after != before
    assert ("security_meta", (("2026-12", 7),)) in after
