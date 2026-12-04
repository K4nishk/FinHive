"""Wave 3, lane W-L: the seams under the loan write routes.

- `delete` with `expected_version` (compare-and-delete): stale, gone, and a lost race;
- `DeleteLoan`: the desktop's refusal of a loan in a pending report is unchanged, the API's
  `allow_pending` lifts it, and a deleted id is held in the month's counter (R4.1);
- `UpdateLoan` and `ExtendLoan`: the strict rules are off for the desktop's call;
- `ProposeLoanDeletion` and `ProposeBulkExtend`: the reports they write.
The routes themselves are in tests/api/test_api_loan_writes.py.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.dtos.loan_dto import ExtendLoanDTO, LoanUpdateDTO, PaidOffRequestDTO
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.loan_errors import (
    LoanInPendingReport,
    LoanNotActive,
    LoanNotFound,
    NoDueDateToExtend,
)
from loan_manager.application.use_cases.loans.delete_loan import DeleteLoan, hold_reference_id
from loan_manager.application.use_cases.loans.extend_loan import ExtendLoan
from loan_manager.application.use_cases.loans.mark_paidoff import MarkPaidOff
from loan_manager.application.use_cases.loans.propose_bulk_extend import ProposeBulkExtend
from loan_manager.application.use_cases.loans.propose_loan_deletion import ProposeLoanDeletion
from loan_manager.application.use_cases.loans.update_loan import UpdateLoan
from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    LoanStatus,
)
from loan_manager.infrastructure.database.models import Base, LoanMetaModel, LoanModel
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.database.versioning import compare_and_delete
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

REF = "2026_03_007"
TODAY = date(2026, 5, 15)


@pytest.fixture
def factory(tmp_path):
    engine = create_sqlite_engine(tmp_path / "writes.db")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def uow_factory(factory):
    return lambda: SqlAlchemyUnitOfWork(factory())


def _loan(ref=REF, due=date(2026, 9, 1), active=True, status=LoanStatus.ACTIVE) -> Loan:
    now = datetime(2026, 3, 1)
    return Loan(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name="borrower",
        borrower_group="bg1",
        depositor_name="depositor",
        depositor_group="dg1",
        amount=Money(120000),
        giving_date=date(2026, 3, 1),
        due_period=6,
        due_date=due,
        status=status,
        is_active=active,
        created_at=now,
        updated_at=now,
    )


def seed(uow_factory, *loans: Loan) -> None:
    with uow_factory() as uow:
        for loan in loans:
            uow.loans.add(loan)
        uow.commit()


def stored_refs(factory) -> list[str]:
    with factory() as session:
        return list(
            session.execute(select(LoanModel.reference_id).order_by(LoanModel.id)).scalars()
        )


def counter(factory, key="2026_03"):
    with factory() as session:
        return session.execute(
            select(LoanMetaModel.last_order).where(LoanMetaModel.year_month == key)
        ).scalar_one_or_none()


# ---- compare-and-delete ---------------------------------------------------------------------


def test_a_delete_naming_an_old_version_is_refused_and_removes_nothing(factory, uow_factory):
    seed(uow_factory, _loan())
    with uow_factory() as uow:
        loan = uow.loans.get_by_reference_id(REF)
        loan.amount = Money(1)
        uow.loans.update(loan)  # now version 2
        uow.commit()

    with uow_factory() as uow, pytest.raises(StaleVersionError) as stale:
        uow.loans.delete(REF, expected_version=1)

    assert stale.value.current_version == 2
    assert stored_refs(factory) == [REF]


def test_a_delete_naming_the_current_version_removes_the_loan(factory, uow_factory):
    seed(uow_factory, _loan())

    with uow_factory() as uow:
        uow.loans.delete(REF, expected_version=1)
        uow.commit()

    assert stored_refs(factory) == []


def test_a_delete_of_a_loan_that_is_gone_names_version_zero_when_a_version_was_given(
    factory, uow_factory
):
    with uow_factory() as uow, pytest.raises(StaleVersionError) as gone:
        uow.loans.delete(REF, expected_version=1)

    assert gone.value.current_version == 0


def test_an_unversioned_delete_of_a_missing_loan_is_still_a_quiet_no_op(uow_factory):
    with uow_factory() as uow:
        uow.loans.delete(REF)  # the desktop's call: unchanged


def test_a_delete_that_loses_a_race_after_the_check_is_refused_with_the_new_version(
    factory, uow_factory
):
    """The check passes on what this session read; another writer commits before our DELETE.
    The DELETE itself is guarded (`WHERE row_version = <read>`) and matches no row."""
    seed(uow_factory, _loan())
    session = factory()
    model = session.execute(select(LoanModel).where(LoanModel.reference_id == REF)).scalar_one()
    with uow_factory() as rival:
        rival.loans.set_inactive(REF)
        rival.commit()

    with pytest.raises(StaleVersionError) as stale:
        compare_and_delete(session, model, 1)

    assert stale.value.current_version == 2
    assert stored_refs(factory) == [REF]
    session.close()


def test_a_delete_that_loses_a_race_to_another_delete_names_version_zero(factory, uow_factory):
    seed(uow_factory, _loan())
    session = factory()
    model = session.execute(select(LoanModel).where(LoanModel.reference_id == REF)).scalar_one()
    with uow_factory() as rival:
        rival.loans.delete(REF)
        rival.commit()

    with pytest.raises(StaleVersionError) as stale:
        compare_and_delete(session, model, 1)

    assert stale.value.current_version == 0
    session.close()


# ---- DeleteLoan -----------------------------------------------------------------------------


def _pending_paidoff(uow_factory, ref=REF):
    MarkPaidOff(uow_factory, EventBus()).execute(
        ref,
        PaidOffRequestDTO(
            paidoff_date=date(2026, 9, 5), interest_rate=Decimal("12"), commission_rate=Decimal("0")
        ),
    )


def test_the_desktops_delete_still_refuses_a_loan_in_a_pending_report(factory, uow_factory):
    seed(uow_factory, _loan())
    _pending_paidoff(uow_factory)

    with pytest.raises(LoanInPendingReport):
        DeleteLoan(uow_factory).execute(REF)

    assert stored_refs(factory) == [REF]


def test_the_refusal_is_still_a_value_error_for_the_desktop(uow_factory):
    seed(uow_factory, _loan())
    _pending_paidoff(uow_factory)

    with pytest.raises(ValueError, match="pending report"):
        DeleteLoan(uow_factory).execute(REF)


def test_allow_pending_deletes_a_loan_that_a_pending_report_names(factory, uow_factory):
    seed(uow_factory, _loan())
    _pending_paidoff(uow_factory)

    DeleteLoan(uow_factory).execute(REF, allow_pending=True)

    assert stored_refs(factory) == []


def test_delete_of_a_missing_loan_is_loan_not_found(uow_factory):
    with pytest.raises(LoanNotFound):
        DeleteLoan(uow_factory).execute(REF)


def test_deleting_a_loan_holds_its_order_in_the_months_counter(factory, uow_factory):
    seed(uow_factory, _loan())  # added through the repository: the counter was never raised
    assert counter(factory) is None

    DeleteLoan(uow_factory).execute(REF)

    assert counter(factory) == 7


def test_deleting_a_loan_never_lowers_a_counter_that_is_ahead(factory, uow_factory):
    seed(uow_factory, _loan())
    with uow_factory() as uow:
        uow.loan_meta.set_last_order("2026_03", 40)
        uow.commit()

    DeleteLoan(uow_factory).execute(REF)

    assert counter(factory) == 40


def test_a_reference_id_that_is_not_a_minted_one_holds_no_counter(uow_factory):
    with uow_factory() as uow:
        hold_reference_id(uow, "not-a-ref")  # no error, nothing to hold


# ---- UpdateLoan and ExtendLoan: the desktop's call is unchanged ------------------------------


def test_update_without_strict_still_accepts_paidoff_and_an_archived_loan(factory, uow_factory):
    seed(
        uow_factory,
        _loan(due=None, status=LoanStatus.OVERDUE),
        _loan(ref="2026_03_008", active=False),
    )

    first = UpdateLoan(uow_factory, FixedClock(TODAY)).execute(
        REF, LoanUpdateDTO(status=LoanStatus.PAIDOFF)
    )
    second = UpdateLoan(uow_factory, FixedClock(TODAY)).execute(
        "2026_03_008", LoanUpdateDTO(amount=5)
    )

    assert first.status == LoanStatus.PAIDOFF and second.amount == 5


def test_strict_update_refuses_an_archived_loan(uow_factory):
    seed(uow_factory, _loan(active=False))

    with pytest.raises(LoanNotActive):
        UpdateLoan(uow_factory, FixedClock(TODAY)).execute(
            REF, LoanUpdateDTO(amount=5), strict=True
        )


def test_update_with_a_stale_version_is_refused_before_any_rule(uow_factory):
    seed(uow_factory, _loan())

    with pytest.raises(StaleVersionError) as stale:
        UpdateLoan(uow_factory, FixedClock(TODAY)).execute(
            REF, LoanUpdateDTO(status=LoanStatus.PAIDOFF), 9, strict=True
        )

    assert stale.value.current_version == 1


def _racing(uow_factory):
    """Units of work that lose a race: right after the loan is read, a rival commits to it
    (version 2), so the use case's own pre-check passes and only the guarded UPDATE can refuse."""

    def make():
        uow = uow_factory()
        real_read = uow.loans.get_by_reference_id

        def read(ref):
            loan = real_read(ref)
            with uow_factory() as rival:
                rival.loans.set_inactive(ref)
                rival.commit()
            return loan

        uow.loans.get_by_reference_id = read
        return uow

    return make


def test_an_edit_that_loses_a_race_after_the_read_is_a_stale_version_not_a_lost_update(
    factory, uow_factory
):
    seed(uow_factory, _loan())

    with pytest.raises(StaleVersionError) as stale:
        UpdateLoan(_racing(uow_factory), FixedClock(TODAY)).execute(
            REF, LoanUpdateDTO(amount=5), 1, strict=False
        )

    assert stale.value.current_version == 2
    with factory() as session:
        assert session.execute(select(LoanModel.amount)).scalar_one() == 120000


def test_an_extend_that_loses_a_race_after_the_read_is_a_stale_version(factory, uow_factory):
    seed(uow_factory, _loan())

    with pytest.raises(StaleVersionError) as stale:
        ExtendLoan(_racing(uow_factory), EventBus(), FixedClock(TODAY)).execute(
            REF, ExtendLoanDTO(extension_period=1), 1
        )

    assert stale.value.current_version == 2
    with factory() as session:
        assert session.execute(select(LoanModel.due_date)).scalar_one() == date(2026, 9, 1)


def test_extend_without_strict_ignores_a_new_due_date_for_a_dated_loan(uow_factory):
    seed(uow_factory, _loan())

    out = ExtendLoan(uow_factory, EventBus(), FixedClock(TODAY)).execute(
        REF, ExtendLoanDTO(extension_period=1, new_due_date=date(2030, 1, 1))
    )

    assert out.due_date == date(2026, 10, 1)


# ---- the reports the proposals write --------------------------------------------------------


def test_a_loan_deletion_proposal_writes_a_delete_report_and_touches_no_loan(factory, uow_factory):
    seed(uow_factory, _loan(), _loan(ref="2026_03_008"))

    report = ProposeLoanDeletion(uow_factory, EventBus()).execute([REF, "2026_03_008", REF])

    assert report.report_mode == CalculationMode.DELETE
    assert [r.reference_id for r in report.records] == [REF, "2026_03_008"]
    assert [r.interest_amount for r in report.records] == [None, None]
    assert stored_refs(factory) == [REF, "2026_03_008"]


def test_a_loan_deletion_proposal_for_a_missing_loan_writes_no_report(uow_factory):
    seed(uow_factory, _loan())

    with pytest.raises(LoanNotFound):
        ProposeLoanDeletion(uow_factory, EventBus()).execute([REF, "2026_03_999"])

    with uow_factory() as uow:
        assert uow.reports.get_all_pending() == []


def test_a_bulk_extend_proposal_figures_the_interest_and_the_new_dates(uow_factory):
    seed(uow_factory, _loan())

    report = ProposeBulkExtend(uow_factory, EventBus()).execute(
        [REF],
        extension_period=3,
        unit=ExtensionPeriodUnit.MONTHS,
        interest_rate=Decimal("12"),
        commission_rate=Decimal("6"),
        tds_flag=True,
    )

    (rec,) = report.records
    assert report.report_mode == CalculationMode.MONTHLY
    assert (rec.post_extension_giving_date, rec.post_extension_due_date) == (
        date(2026, 9, 1),
        date(2026, 12, 1),
    )
    assert str(rec.interest_amount) == "3600.00"  # 120000 x 12% x 3 / 12
    assert str(rec.commission_amount) == "1800.00"
    assert str(rec.tds_amount) == "360.00" and str(rec.chq_amount) == "3240.00"
    assert (rec.borrower_group, rec.due_period) == ("bg1", 6)


def test_a_bulk_extend_proposal_refuses_a_loan_with_no_due_date_and_writes_no_report(uow_factory):
    seed(uow_factory, _loan(), _loan(ref="2026_03_008", due=None, status=LoanStatus.OVERDUE))

    with pytest.raises(NoDueDateToExtend):
        ProposeBulkExtend(uow_factory, EventBus()).execute(
            [REF, "2026_03_008"],
            extension_period=1,
            unit=ExtensionPeriodUnit.MONTHS,
            interest_rate=Decimal("12"),
        )

    with uow_factory() as uow:
        assert uow.reports.get_all_pending() == []
