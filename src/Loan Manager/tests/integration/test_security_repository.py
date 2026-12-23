"""Security repository integration tests."""
from datetime import date, datetime

import pytest
from loan_manager.domain.entities.security import Security
from loan_manager.domain.repositories.security_repository import (
    DuplicateReferenceIdError,
    SecurityNotFoundError,
)
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.repositories.sqlalchemy_security_repo import (
    SqlAlchemySecurityRepository,
    security_entity_to_model,
)
from sqlalchemy.exc import IntegrityError


def _make_security(
    ref_id: str = "2026_03_001",
    borrower_name: str = "test_borrower",
    borrower_group: str = "bg1",
    depositor_name: str = "test_depositor",
    depositor_group: str = "dg1",
    amount: int = 10000,
    giving_date: date = date(2026, 1, 1),
    due_date: date | None = date(2026, 4, 1),
    status: SecurityStatus = SecurityStatus.ACTIVE,
    is_active: bool = True,
) -> Security:
    now = datetime.now()
    return Security(
        id=None,
        reference_id=ReferenceId(ref_id),
        borrower_name=borrower_name,
        borrower_group=borrower_group,
        depositor_name=depositor_name,
        depositor_group=depositor_group,
        amount=Money(amount),
        giving_date=giving_date,
        due_period=None,
        due_date=due_date,
        status=status,
        is_active=is_active,
        created_at=now,
        updated_at=now,
    )


class TestSqlAlchemySecurityRepository:
    def test_add_and_get_by_reference_id(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        security = _make_security()
        saved = repo.add(security)
        db_session.commit()

        retrieved = repo.get_by_reference_id("2026_03_001")
        assert retrieved is not None
        assert str(retrieved.reference_id) == "2026_03_001"
        assert retrieved.borrower_name == "test_borrower"
        assert int(retrieved.amount) == 10000

    def test_add_on_an_existing_reference_id_raises_and_leaves_the_security_untouched(
        self, db_session
    ):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security(borrower_name="first", amount=111))
        db_session.commit()

        with pytest.raises(DuplicateReferenceIdError) as err:
            repo.add(_make_security(borrower_name="second", amount=222))

        assert err.value.reference_id == "2026_03_001"
        assert "second" not in str(err.value)
        kept = repo.get_by_reference_id("2026_03_001")
        assert (kept.borrower_name, int(kept.amount)) == ("first", 111)

    def test_a_failed_add_leaves_the_unit_of_work_usable(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001"))
        with pytest.raises(DuplicateReferenceIdError):
            repo.add(_make_security("2026_03_001"))
        repo.add(_make_security("2026_03_002"))
        db_session.commit()
        assert repo.get_by_reference_id("2026_03_001") is not None
        assert repo.get_by_reference_id("2026_03_002") is not None

    def test_add_refuses_any_preset_database_id_and_inserts_nothing(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        ghost = _make_security("2026_03_001")
        ghost.id = 4242  # no such row: only the guard can stop the insert

        with pytest.raises(ValueError):
            repo.add(ghost)

        assert repo.get_by_reference_id("2026_03_001") is None

    def test_update_changes_the_security_with_that_database_id(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        saved = repo.add(_make_security())
        db_session.commit()

        saved.borrower_name = "updated_borrower"
        saved.updated_at = datetime.now()
        repo.update(saved)
        db_session.commit()

        retrieved = repo.get_by_reference_id("2026_03_001")
        assert retrieved.id == saved.id
        assert retrieved.borrower_name == "updated_borrower"

    def test_update_on_a_missing_database_id_raises_and_inserts_nothing(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        ghost = _make_security("2026_03_009")
        ghost.id = 4242

        with pytest.raises(SecurityNotFoundError) as err:
            repo.update(ghost)

        assert err.value.key == 4242
        assert repo.get_by_reference_id("2026_03_009") is None

    def test_update_on_a_security_with_no_id_raises_even_if_its_reference_id_exists(
        self, db_session
    ):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security(borrower_name="stored"))
        db_session.commit()

        with pytest.raises(SecurityNotFoundError):
            repo.update(_make_security(borrower_name="intruder"))
        assert repo.get_by_reference_id("2026_03_001").borrower_name == "stored"

    def test_update_never_renames_a_security_even_to_a_free_reference_id(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        first = repo.add(_make_security("2026_03_001", borrower_name="first"))
        db_session.commit()
        first.borrower_name = "changed"
        first.reference_id = ReferenceId("2026_03_007")  # free: nothing holds it

        with pytest.raises(SecurityNotFoundError):
            repo.update(first)

        assert repo.get_by_reference_id("2026_03_007") is None
        assert repo.get_by_reference_id("2026_03_001").borrower_name == "first"

    @pytest.mark.sqlite_only("SQLite reuses a deleted row's id; a Postgres sequence never does")
    def test_update_never_writes_onto_a_security_that_reused_the_database_id(self, db_session):
        """SQLite hands a deleted security's id to the next insert. A writer that
        read X must not write X's fields onto Z, which now holds X's id."""
        repo = SqlAlchemySecurityRepository(db_session)
        x = repo.add(_make_security("2026_03_001", borrower_name="x-borrower", amount=100))
        db_session.commit()
        repo.delete("2026_03_001")
        z = repo.add(_make_security("2026_03_002", borrower_name="z-borrower", amount=777))
        db_session.commit()
        assert z.id == x.id  # the reuse this test is about

        x.depositor_name = "edited"
        with pytest.raises(SecurityNotFoundError):
            repo.update(x)

        kept = repo.get_by_reference_id("2026_03_002")
        assert (kept.borrower_name, int(kept.amount), kept.depositor_name) == (
            "z-borrower", 777, "test_depositor",
        )

    def test_not_found_error_shows_a_plain_sentence_not_the_key(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        ghost = _make_security("2026_03_009")
        ghost.id = 4242
        with pytest.raises(SecurityNotFoundError) as err:
            repo.update(ghost)
        assert "4242" not in str(err.value)
        assert "Reload and try again" in str(err.value)
        assert err.value.key == 4242

    def test_replace_overwrites_exactly_the_security_with_that_reference_id(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        target = repo.add(_make_security("2026_03_001", borrower_name="old", amount=100))
        repo.add(_make_security("2026_03_002", borrower_name="bystander", amount=200))
        db_session.commit()

        incoming = _make_security("2026_03_001", borrower_name="new", amount=999)
        incoming.id = target.id
        repo.replace("2026_03_001", incoming)
        db_session.commit()

        changed = repo.get_by_reference_id("2026_03_001")
        assert (changed.id, changed.borrower_name, int(changed.amount)) == (target.id, "new", 999)
        other = repo.get_by_reference_id("2026_03_002")
        assert (other.borrower_name, int(other.amount)) == ("bystander", 200)

    def test_replace_on_a_missing_reference_id_raises(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        with pytest.raises(SecurityNotFoundError):
            repo.replace("2026_03_001", _make_security("2026_03_001"))
        assert repo.get_by_reference_id("2026_03_001") is None

    def test_replace_refuses_a_security_whose_id_belongs_to_another_row(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001", borrower_name="target"))
        other = repo.add(_make_security("2026_03_002", borrower_name="other"))
        db_session.commit()

        stale = _make_security("2026_03_001", borrower_name="stale")
        stale.id = other.id
        with pytest.raises(SecurityNotFoundError):
            repo.replace("2026_03_001", stale)
        assert repo.get_by_reference_id("2026_03_001").borrower_name == "target"
        assert repo.get_by_reference_id("2026_03_002").borrower_name == "other"

    def test_get_all_active_returns_only_active(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001", is_active=True))
        repo.add(_make_security("2026_03_002", is_active=False))
        db_session.commit()

        active = repo.get_all_active()
        assert len(active) == 1
        assert str(active[0].reference_id) == "2026_03_001"

    def test_delete_removes_security(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security())
        db_session.commit()

        repo.delete("2026_03_001")
        db_session.commit()

        assert repo.get_by_reference_id("2026_03_001") is None

    def test_bulk_update_status(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001", status=SecurityStatus.ACTIVE))
        repo.add(_make_security("2026_03_002", status=SecurityStatus.ACTIVE))
        db_session.commit()

        repo.bulk_update_status([
            ("2026_03_001", SecurityStatus.OVERDUE),
            ("2026_03_002", SecurityStatus.PENDING),
        ])
        db_session.commit()

        l1 = repo.get_by_reference_id("2026_03_001")
        l2 = repo.get_by_reference_id("2026_03_002")
        assert l1.status == SecurityStatus.OVERDUE
        assert l2.status == SecurityStatus.PENDING

    def test_get_unique_values(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001", borrower_group="bg1"))
        repo.add(_make_security("2026_03_002", borrower_group="bg2"))
        repo.add(_make_security("2026_03_003", borrower_group="bg1"))
        db_session.commit()

        values = repo.get_unique_values("borrower_group")
        assert sorted(values) == ["bg1", "bg2"]

    def test_filter_by_borrower_group(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001", borrower_group="bg1"))
        repo.add(_make_security("2026_03_002", borrower_group="bg2"))
        repo.add(_make_security("2026_03_003", borrower_group="bg1"))
        db_session.commit()

        results = repo.get_all_active({"borrower_group": "bg1"})
        assert len(results) == 2

    def test_no_due_date_included_in_name_filters(self, db_session):
        """Securities with no due_date are included when filtering by
        name/group (not by_months)."""
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001", borrower_group="bg1", due_date=None))
        repo.add(_make_security("2026_03_002", borrower_group="bg1", due_date=date(2026, 5, 1)))
        db_session.commit()

        results = repo.get_all_active({"borrower_group": "bg1"})
        assert len(results) == 2

    def test_bulk_update_dates(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(
            _make_security("2026_03_001", giving_date=date(2026, 1, 1), due_date=date(2026, 4, 1))
        )
        db_session.commit()

        repo.bulk_update_dates([{
            "reference_id": "2026_03_001",
            "giving_date": date(2026, 4, 1),
            "due_date": date(2026, 7, 1),
        }])
        db_session.commit()

        security = repo.get_by_reference_id("2026_03_001")
        assert security.giving_date == date(2026, 4, 1)
        assert security.due_date == date(2026, 7, 1)

    def test_set_inactive(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        repo.add(_make_security("2026_03_001"))
        db_session.commit()

        repo.set_inactive("2026_03_001")
        db_session.commit()

        security = repo.get_by_reference_id("2026_03_001")
        assert security.is_active is False
        assert security.status == SecurityStatus.PAIDOFF

    def test_get_by_reference_id_not_found(self, db_session):
        repo = SqlAlchemySecurityRepository(db_session)
        assert repo.get_by_reference_id("nonexistent") is None


class _FakePostgresError(Exception):
    """What asyncpg or psycopg2 raises, reduced to the fields the check reads."""

    def __init__(self, text, sqlstate=None, pgcode=None, constraint=None):
        super().__init__(text)
        if sqlstate is not None:
            self.sqlstate = sqlstate
        if pgcode is not None:
            self.pgcode = pgcode
        self.diag = type("Diag", (), {"constraint_name": constraint})()


def _clash(orig) -> bool:
    return SqlAlchemySecurityRepository._is_reference_id_clash(IntegrityError("INSERT", {}, orig))


class TestReferenceIdClashDetection:
    """Postgres cannot run in the sandbox, so its branch is tested on constructed
    errors with the shape the drivers give (sqlstate 23505, constraint name)."""

    def _sqlite_error(self, db_session, model) -> IntegrityError:
        try:
            with db_session.begin_nested():
                db_session.add(model)
                db_session.flush()
        except IntegrityError as exc:
            return exc
        raise AssertionError("expected an IntegrityError")

    def test_sqlite_unique_reference_id_is_a_clash(self, db_session):
        SqlAlchemySecurityRepository(db_session).add(_make_security("2026_03_001"))
        exc = self._sqlite_error(
            db_session, security_entity_to_model(_make_security("2026_03_001"))
        )
        assert SqlAlchemySecurityRepository._is_reference_id_clash(exc) is True

    def test_sqlite_unique_primary_key_is_not_a_clash(self, db_session):
        first = SqlAlchemySecurityRepository(db_session).add(_make_security("2026_03_001"))
        other = security_entity_to_model(_make_security("2026_03_002"))
        other.id = first.id
        exc = self._sqlite_error(db_session, other)
        assert SqlAlchemySecurityRepository._is_reference_id_clash(exc) is False

    def test_sqlite_not_null_on_reference_id_is_not_a_clash(self, db_session):
        model = security_entity_to_model(_make_security("2026_03_003"))
        model.reference_id = None
        exc = self._sqlite_error(db_session, model)
        assert "reference_id" in str(exc.orig)  # the text names the column
        assert SqlAlchemySecurityRepository._is_reference_id_clash(exc) is False

    def test_sqlite_not_null_on_another_column_is_not_a_clash(self, db_session):
        model = security_entity_to_model(_make_security("2026_03_004"))
        model.status = None
        exc = self._sqlite_error(db_session, model)
        assert SqlAlchemySecurityRepository._is_reference_id_clash(exc) is False

    @pytest.mark.parametrize(
        "constraint", ["ix_securities_reference_id", "securities_org_id_reference_id_key"]
    )
    def test_postgres_unique_violation_on_the_reference_id_constraint_is_a_clash(self, constraint):
        err = _FakePostgresError(
            f'duplicate key value violates unique constraint "{constraint}"',
            sqlstate="23505", constraint=constraint,
        )
        assert _clash(err) is True

    def test_postgres_unique_violation_read_through_pgcode_is_a_clash(self):
        err = _FakePostgresError(
            'duplicate key value violates unique constraint "ix_securities_reference_id"',
            pgcode="23505", constraint="ix_securities_reference_id",
        )
        assert _clash(err) is True

    def test_postgres_unique_violation_on_the_primary_key_is_not_a_clash(self):
        err = _FakePostgresError(
            'duplicate key value violates unique constraint "securities_pkey"\n'
            "DETAIL:  Key (id)=(5) already exists.",
            sqlstate="23505", constraint="securities_pkey",
        )
        assert _clash(err) is False

    def test_postgres_not_null_that_names_reference_id_is_not_a_clash(self):
        err = _FakePostgresError(
            'null value in column "reference_id" of relation "securities" violates not-null constraint',
            sqlstate="23502",
        )
        assert _clash(err) is False
