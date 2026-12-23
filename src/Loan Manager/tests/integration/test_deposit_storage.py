"""Deposits (wave 5, lane DEPOSITS, Q209): a second list beside `securities`, with the same encrypted
columns, blind indexes, versions and row-level security. SQLite, and Postgres when
`FINHIVE_TEST_POSTGRES_URL` is set (the shared engine fixtures).
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from loan_manager.domain.entities.security import Security
from loan_manager.domain.repositories.security_repository import DuplicateReferenceIdError
from loan_manager.domain.services.reference_id_service import (
    DepositReferenceIdService,
    ReferenceIdService,
)
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from loan_manager.infrastructure.database import row_security
from loan_manager.infrastructure.database.models import DepositModel, SecurityModel
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.security import key_provider, key_rotation
from loan_manager.infrastructure.security.key_provider import set_active_key_ring
from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

from finhive.db.encryption import decrypt_field
from finhive.db.keys import KeyRing

NOW = datetime(2026, 5, 1)
NAME, GROUP, AMOUNT = "zorbaxquill", "wendelmarsh", 7654321


def _record(ref: str, borrower: str = NAME, amount: int = AMOUNT) -> Security:
    return Security(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=borrower,
        borrower_group=GROUP,
        depositor_name="meera iyer",
        depositor_group=None,
        amount=Money(amount),
        giving_date=date(2026, 1, 1),
        due_period=None,
        due_date=date(2026, 9, 1),
        status=SecurityStatus.ACTIVE,
        is_active=True,
        created_at=NOW,
        updated_at=NOW,
    )


@pytest.fixture
def uow(in_memory_engine):
    factory = sessionmaker(bind=in_memory_engine, expire_on_commit=False)
    return lambda: SqlAlchemyUnitOfWork(factory())


def test_the_d_of_a_deposit_id_is_in_one_constant_and_the_two_numberings_do_not_mix():
    assert str(DepositReferenceIdService.build(2026, 12, 1)) == "D2026_12_1"
    assert str(ReferenceIdService.build(2026, 12, 1)) == "2026_12_001"
    assert DepositReferenceIdService.parse("D2026_12_1") == (2026, 12, 1)
    with pytest.raises(ValueError):
        DepositReferenceIdService.parse("2026_12_001")
    with pytest.raises(ValueError):
        ReferenceIdService.parse("D2026_12_1")


def test_a_deposit_is_stored_apart_from_the_securities(uow):
    with uow() as work:
        work.deposits.add(_record("D2026_05_1"))
        work.commit()
    with uow() as work:
        assert work.securities.get_all_active() == []
        assert work.securities.get_by_reference_id("D2026_05_1") is None
        assert [str(d.reference_id) for d in work.deposits.get_all_active()] == ["D2026_05_1"]
        assert work.securities.get_unique_values("borrower_name") == []
        assert work.deposits.get_unique_values("borrower_name") == [NAME]


def test_a_deposit_is_encrypted_at_rest_and_found_through_its_blind_index(uow, in_memory_engine):
    with uow() as work:
        work.deposits.add(_record("D2026_05_1"))
        work.commit()
    with in_memory_engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM deposits")).one()._mapping
    stored = b"|".join(
        bytes(v) if isinstance(v, bytes | memoryview) else str(v).encode() for v in row.values()
    )
    for secret in (NAME, GROUP, str(AMOUNT), "meera iyer"):
        assert secret.encode() not in stored
    assert row["borrower_name_bidx"] is not None and row["key_version"] == 1
    with uow() as work:
        found = work.deposits.get_all_active({"borrower_name": NAME.upper()})
    assert [int(d.amount) for d in found] == [AMOUNT]


def test_a_deposit_reference_id_is_unique_and_its_row_has_a_version(uow):
    with uow() as work:
        work.deposits.add(_record("D2026_05_1"))
        work.commit()
    with uow() as work:
        with pytest.raises(DuplicateReferenceIdError):
            work.deposits.add(_record("D2026_05_1", borrower="other"))
        saved = work.deposits.get_by_reference_id("D2026_05_1")
        saved.amount = Money(5)
        assert work.deposits.update(saved, expected_version=1).row_version == 2
        work.commit()


def test_the_counters_of_the_two_lists_are_apart(uow):
    with uow() as work:
        work.deposit_meta.raise_last_order("2026_05", 7)
        work.commit()
    with uow() as work:
        assert work.security_meta.get_last_order("2026_05") is None
        assert work.deposit_meta.get_last_order("2026_05") == 7


def test_a_key_rotation_re_encrypts_the_deposits_and_they_still_read(uow, in_memory_engine):
    """The new key alone must open the row afterwards, and its blind index must be the new one."""
    with uow() as work:
        work.deposits.add(_record("D2026_05_1"))
        work.commit()
    ring = KeyRing(current_version=2, masters={1: b"\x42" * 32, 2: b"\x17" * 32})
    assert key_rotation.reencrypt(in_memory_engine, ring) == 1
    set_active_key_ring(KeyRing(current_version=2, masters={2: b"\x17" * 32}))
    with uow() as work:
        found = work.deposits.get_all_active({"borrower_name": NAME})
    assert [(d.borrower_name, int(d.amount)) for d in found] == [(NAME, AMOUNT)]


def test_the_start_up_key_check_reads_the_deposits(uow, in_memory_engine):
    """A ledger whose only ciphertext is deposits must still refuse the wrong key."""
    with uow() as work:
        work.deposits.add(_record("D2026_05_1"))
        work.commit()
    blob = key_provider.sample_ciphertext_in_engine(in_memory_engine)
    assert blob is not None and decrypt_field(blob, KeyRing(1, {1: b"\x42" * 32}).key_data(1))
    assert key_provider.key_versions_in_engine(in_memory_engine) == {1}


def _columns(engine, table):
    return {
        (c["name"], str(c["type"]), c["nullable"]) for c in inspect(engine).get_columns(table)
    }


def test_0017_makes_the_tables_the_model_names_and_the_downgrade_drops_them(in_memory_engine):
    """The migration and `create_all` must agree column by column, or an upgraded ledger and a
    new one differ."""
    from_model = {t: _columns(in_memory_engine, t) for t in ("deposits", "deposit_meta")}
    upgrade_to_head(in_memory_engine)  # already there: left alone
    downgrade_to(in_memory_engine, "0016_ask_usage")
    names = inspect(in_memory_engine).get_table_names()
    assert "deposits" not in names and "deposit_meta" not in names and "loans" in names
    upgrade_to_head(in_memory_engine)
    assert {t: _columns(in_memory_engine, t) for t in from_model} == from_model
    indexes = {i["name"]: i["unique"] for i in inspect(in_memory_engine).get_indexes("deposits")}
    assert bool(indexes["ix_deposits_reference_id"]) is True
    assert {f"ix_deposits_{c}_bidx" for c in ("borrower_name", "depositor_name")} <= set(indexes)
    assert DepositModel.__table__.columns.keys() == SecurityModel.__table__.columns.keys()
    if in_memory_engine.dialect.name != "sqlite":
        assert row_security.tables_without_rls(in_memory_engine).count("deposits") == 0
        assert row_security.tables_without_rls(in_memory_engine).count("deposit_meta") == 0


def test_the_0017_downgrade_refuses_while_deposits_holds_rows(in_memory_engine):
    """N2: dropping the table and its counter would let old reference ids be issued again."""
    upgrade_to_head(in_memory_engine)
    factory = sessionmaker(bind=in_memory_engine, expire_on_commit=False)
    with SqlAlchemyUnitOfWork(factory()) as uow:
        uow.deposits.add(_record("D2026_05_1"))
        uow.commit()
    with pytest.raises(RuntimeError, match="holds deposits"):
        downgrade_to(in_memory_engine, "0016_ask_usage")
    with SqlAlchemyUnitOfWork(factory()) as uow:
        assert uow.deposits.get_by_reference_id("D2026_05_1") is not None
