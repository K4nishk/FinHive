"""C3 N2: the start-up key check sees every encrypted table of a server ledger.

`key_versions_in_engine` and `sample_ciphertext_in_engine` walked `Base.metadata` only. They missed
`hosted_key_state` (on `HostedBase`, lane KEYDUE) and `reports.user_request_ct` (`reports` has no
`key_version` column). After a rotation, a writer that still held the old key could save the
reminder list or draft a report; the owner then unmapped the old key, the start passed, and every
daily reminder failed and `GET /api/account/key/reminders` answered 500.

Each test gets a database of its own on the server `FINHIVE_TEST_POSTGRES_URL` names and skips
when it is unset. The keys are made up for these tests.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import date, datetime

import pytest
from loan_manager.infrastructure.database import database_url
from loan_manager.infrastructure.database.models import (
    Base,
    HostedBase,
    HostedKeyStateModel,
    ReportModel,
    SecurityModel,
)
from loan_manager.infrastructure.database.schema import ensure_schema
from loan_manager.infrastructure.security.key_provider import (
    KeyConfigurationError,
    key_versions_in_engine,
    load_or_create_keys,
    set_active_key_ring,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from finhive.db.keys import KeyRing
from tests import postgres_support as pg

OLD = b"\x61" * 32
NEW = b"\x62" * 32
OLD_RING = KeyRing(current_version=1, masters={1: OLD})
NEW_RING = KeyRing(current_version=2, masters={2: NEW})
NOW = datetime(2026, 12, 18, 9, 0)


def _env(*versions: int) -> dict[str, str]:
    keys = {1: OLD, 2: NEW}
    return {
        "FINHIVE_KEY_VERSION": str(max(versions)),
        **{f"FINHIVE_MASTER_KEY_V{v}": base64.b64encode(keys[v]).decode() for v in versions},
    }


@pytest.fixture
def engine(tmp_path) -> Iterator[Engine]:
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        eng = database_url.create_database_engine(url)
        try:
            ensure_schema(eng)
            Base.metadata.create_all(eng)
            HostedBase.metadata.create_all(eng)
            yield eng
        finally:
            set_active_key_ring(NEW_RING)
            eng.dispose()


def _security_under_the_new_key(engine: Engine) -> None:
    """The first encrypted row the check meets (`securities` sorts before `reports`)."""
    set_active_key_ring(NEW_RING)
    with Session(engine) as s:
        s.add(
            SecurityModel(
                reference_id="2026_12_0001", borrower_name="new borrower", borrower_group="g",
                depositor_name="d", depositor_group="dg", amount=1000,
                giving_date=date(2026, 12, 18), status="Active", is_active=True,
                created_at=NOW, updated_at=NOW,
            )
        )
        s.commit()


def _start(engine: Engine, *versions: int):
    return load_or_create_keys(_env(*versions), None, db_paths=[], engine=engine, server=True)


def test_the_check_sees_the_key_version_of_the_hosted_key_state_row(engine: Engine) -> None:
    set_active_key_ring(OLD_RING)
    with Session(engine) as s:
        s.add(
            HostedKeyStateModel(
                id=1, rotated_on=date(2026, 12, 1), rotated_key_version=1, reminders_sent="",
                reminder_addresses=["owner@example.test"], key_version=1, updated_at=NOW,
            )
        )
        s.commit()

    assert key_versions_in_engine(engine) == {1}


def test_a_start_without_the_key_that_the_reminder_list_is_under_refuses(engine: Engine) -> None:
    _security_under_the_new_key(engine)
    set_active_key_ring(OLD_RING)  # a writer that still held the old key saved the list
    with Session(engine) as s:
        s.add(
            HostedKeyStateModel(
                id=1, rotated_on=date(2026, 12, 1), rotated_key_version=2, reminders_sent="",
                reminder_addresses=["owner@example.test"], key_version=1, updated_at=NOW,
            )
        )
        s.commit()

    with pytest.raises(KeyConfigurationError, match="cannot read"):
        _start(engine, 2)  # the old key is unmapped: the list could not be read
    assert _start(engine, 1, 2).current_version == 2  # both mapped: fine


def test_a_start_without_the_key_a_report_is_under_refuses(engine: Engine) -> None:
    """`reports` has no `key_version` column, so it is checked by trying a master on its own
    stored value, whichever other row the check meets first."""
    _security_under_the_new_key(engine)
    set_active_key_ring(OLD_RING)  # an old-key writer drafted a report after the job ran
    with Session(engine) as s:
        s.add(
            ReportModel(
                report_id="RPT_20261218_1", report_mode="Monthly", status="Pending", actor="AGENT",
                user_request="extend the security", created_at=NOW, updated_at=NOW,
            )
        )
        s.commit()

    with pytest.raises(KeyConfigurationError, match="cannot read"):
        _start(engine, 2)
    assert _start(engine, 1, 2).current_version == 2


def test_a_ledger_with_everything_under_the_new_key_starts_with_only_the_new_key(
    engine: Engine,
) -> None:
    _security_under_the_new_key(engine)
    set_active_key_ring(NEW_RING)
    with Session(engine) as s:
        s.add(
            ReportModel(
                report_id="RPT_20261218_1", report_mode="Monthly", status="Pending", actor="AGENT",
                user_request="extend the security", created_at=NOW, updated_at=NOW,
            )
        )
        s.add(
            HostedKeyStateModel(
                id=1, rotated_on=date(2026, 12, 1), rotated_key_version=2, reminders_sent="",
                reminder_addresses=["owner@example.test"], key_version=2, updated_at=NOW,
            )
        )
        s.commit()

    assert _start(engine, 2).current_version == 2
