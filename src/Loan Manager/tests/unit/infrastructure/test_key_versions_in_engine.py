"""The start-up key check and the key versions a ledger names (lane KEYROT item 2, H-Q31).

`key_versions_in_engine` lists the `key_version` every row names. On a server ledger the start-up
check refuses a version no loaded master covers
(tests/integration/test_hosted_two_keys_on_postgres.py).
A desktop ledger is a SQLite file with a key file that keeps every old master, so the check does
not apply there: a row that names an unloaded version is left to the sample read it always had.
"""

from __future__ import annotations

from datetime import date, datetime

from loan_manager.infrastructure.database.models import Base, SecurityModel
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.security import key_provider
from loan_manager.infrastructure.security.key_provider import set_active_key_ring
from sqlalchemy import text
from sqlalchemy.orm import Session

from finhive.db.keys import KeyRing

NEW = KeyRing(current_version=2, masters={2: b"\x72" * 32})
WHEN = datetime(2026, 12, 18, 9, 0)


def _ledger(tmp_path):
    """A SQLite ledger with one security written under key 2 but stamped as key version 1."""
    engine = create_sqlite_engine(tmp_path / "loans.db")
    Base.metadata.create_all(engine)
    set_active_key_ring(NEW)
    with Session(engine) as s:
        s.add(
            SecurityModel(
                reference_id="2026_12_0001", borrower_name="asha rao", borrower_group="g",
                depositor_name="dev kumar", depositor_group="d", amount=1000,
                giving_date=date(2026, 12, 1), status="Active", is_active=True,
                created_at=WHEN, updated_at=WHEN,
            )
        )
        s.commit()
    with engine.begin() as conn:
        conn.execute(text("UPDATE securities SET key_version = 1"))
    return engine


def test_the_versions_a_ledger_names_are_listed(tmp_path) -> None:
    engine = _ledger(tmp_path)
    try:
        assert key_provider.key_versions_in_engine(engine) == {1}
    finally:
        engine.dispose()


def test_a_sqlite_ledger_that_names_an_unloaded_version_is_not_refused_by_the_version_check(
    tmp_path,
) -> None:
    engine = _ledger(tmp_path)
    try:
        ring = key_provider._verify_reads(NEW, [], "the test", engine)  # the sample reads: key 2
        assert ring is NEW
    finally:
        engine.dispose()
