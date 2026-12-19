"""Month-to-date cloud spend, and the reservation that holds the cap (lane F #74,
lane S #85).

Since Q38 the meter works on the SPEND FILE of one API key (`infrastructure/llm/spend_store.py`),
not on a ledger: the table is the same `spend_ledger` shape, but the file is outside every ledger
and shared by every process that uses the key. What counts toward the cap this month: every
`spend_ledger` row of that file, the real cost once the call has settled, else the estimate
reserved before it was sent. (Turns recorded in a ledger's `agent_turns` before Q38 are no longer
added: the spend file is the one count.)

`reserve` is also where the daily call cap (Q21) is enforced: each reservation IS one
request sent to a cloud model, so the day's requests are the day's ledger rows, counted
under the same write lock and written in the same transaction. The day is the IST
calendar day (midnight Asia/Kolkata), by the meter's own clock.

`reserve` is the one place the cap is enforced. It takes a write lock on the
spend file, adds up the month, and only then writes its reservation, so two
turns in two processes (the desktop and the API) cannot both spend the same
headroom. SQLite: `BEGIN IMMEDIATE`, issued by the engine's `begin` event when the
session asks for it (`session.py`, no raw SQL here). PostgreSQL: a transaction-scoped
advisory lock. Any failure to read or write the ledger refuses the call (fail towards
spending less); it is never read as "nothing spent".

Reads only plaintext columns (`created_at`, `id`, the two cost strings), in their own sessions.
"""
from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from loan_manager.application.agent.llm_router import (
    DailyCapReachedError,
    PersonDailyCapReachedError,
    PersonLimit,
    SpendCapReachedError,
    SpendLedgerUnavailableError,
    ist_day_window_utc,
)
from loan_manager.infrastructure.database.models import AskUsageModel, SpendLedgerModel
from loan_manager.infrastructure.database.session import SQLITE_WRITE_LOCK

logger = logging.getLogger(__name__)

_PLACES = Decimal("0.000001")
_ADVISORY_LOCK_KEY = 85  # issue #85: one cap, one lock, for every process on the ledger
_SETTLE_ATTEMPTS = 3


def _amount_text(amount: Decimal) -> str:
    return format(Decimal(amount).quantize(_PLACES, rounding=ROUND_HALF_UP), "f")


def _sum(values) -> Decimal:
    total = Decimal(0)
    for raw in values:
        try:
            total += Decimal(raw)
        except (InvalidOperation, TypeError):
            logger.warning("spend ledger cost not numeric")
    return total


class SqlAlchemySpendMeter:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        per_person: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._now = now
        # True only for the SERVER ledger (table `ask_usage`, Alembic 0016, Q204): the desktop's
        # spend file has no such table and never counts per person.
        self._per_person = per_person

    def _month_start(self) -> datetime:
        return self._now_utc().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def _now_utc(self) -> datetime:
        """The clock's instant as naive UTC: what the rows store, and what the day and month
        windows are measured in. A clock in any zone (IST, local) gives the same instant, so
        the daily cap holds whatever clock the caller passes."""
        return self._now().astimezone(timezone.utc).replace(tzinfo=None)

    def _spent(self, session: Session) -> Decimal:
        return _sum(
            session.execute(
                select(
                    func.coalesce(SpendLedgerModel.settled_usd, SpendLedgerModel.reserved_usd)
                ).where(SpendLedgerModel.created_at >= self._month_start())
            ).scalars()
        )

    # -- SpendMeter ----------------------------------------------------------

    def month_to_date_usd(self) -> Decimal:
        session = self._session_factory()
        try:
            try:
                return self._spent(session)
            except (OperationalError, ProgrammingError):
                # The table is not there: a reading shows nothing spent. A
                # reservation, below, still refuses (fail towards spending less).
                session.rollback()
                return Decimal(0)
        finally:
            with contextlib.suppress(Exception):
                session.close()

    def recorded_usd(self) -> Decimal:
        return self.month_to_date_usd()

    # -- SpendLedger ---------------------------------------------------------

    @staticmethod
    def _take_write_lock(session: Session) -> None:
        name = session.get_bind().dialect.name
        if name == "sqlite":
            # The engine's `begin` event (session.py) turns this option into
            # BEGIN IMMEDIATE. An engine without that hook leaves no transaction
            # open here, and nothing would hold the lock: refuse, never go unlocked.
            connection = session.connection(execution_options={SQLITE_WRITE_LOCK: True})
            if not connection.connection.dbapi_connection.in_transaction:
                raise SpendLedgerUnavailableError("the engine has no write-lock hook")
        elif name == "postgresql":
            # Transaction-scoped; READ COMMITTED (the default) is assumed, so the
            # month is read after the lock is won (review N5).
            session.execute(select(func.pg_advisory_xact_lock(_ADVISORY_LOCK_KEY)))
        else:  # no lock we can name: refuse rather than reserve unlocked
            raise SpendLedgerUnavailableError("no write lock for this database")

    def calls_today(self) -> int:
        """Requests sent to a cloud model so far today (IST): the ledger rows since midnight."""
        session = self._session_factory()
        try:
            return self._calls_today(session)
        finally:
            with contextlib.suppress(Exception):
                session.close()

    def _calls_today(self, session: Session) -> int:
        # Rows since midnight IST, with no upper bound: a clock set back a day then counts the
        # newer rows too, which fails towards fewer calls (review N4).
        start, _end = ist_day_window_utc(self._now())
        return int(
            session.execute(
                select(func.count())
                .select_from(SpendLedgerModel)
                .where(SpendLedgerModel.created_at >= start)
            ).scalar_one()
        )

    def _person_calls_today(self, session: Session, user_id: str) -> int:
        start, _end = ist_day_window_utc(self._now())
        return int(
            session.execute(
                select(func.count())
                .select_from(AskUsageModel)
                .where(AskUsageModel.asked_by == user_id, AskUsageModel.created_at >= start)
            ).scalar_one()
        )

    def person_calls_today(self, user_id: str) -> int:
        """Requests sent for one person so far today (IST). 0 where the ledger does not count
        per person."""
        if not self._per_person:
            return 0
        session = self._session_factory()
        try:
            return self._person_calls_today(session, user_id)
        finally:
            with contextlib.suppress(Exception):
                session.close()

    def reserve(
        self,
        turn_id: str,
        estimate: Decimal,
        cap: Decimal,
        daily_cap: int | None = None,
        person: PersonLimit | None = None,
    ) -> str:
        session: Session | None = None
        try:
            session = self._session_factory()
            self._take_write_lock(session)
            counted = person if self._per_person else None  # the file meter ignores a person
            if (
                counted is not None
                and self._person_calls_today(session, counted.user_id) >= counted.daily_calls
            ):
                session.rollback()
                raise PersonDailyCapReachedError(
                    "this person's daily call cap would be passed", counted.daily_calls
                )
            if daily_cap is not None and self._calls_today(session) >= daily_cap:
                session.rollback()
                raise DailyCapReachedError("the daily call cap would be passed", daily_cap)
            if self._spent(session) + Decimal(estimate) > Decimal(cap):
                session.rollback()
                raise SpendCapReachedError("the monthly cloud spending cap would be passed")
            reservation = uuid.uuid4().hex
            session.add(
                SpendLedgerModel(
                    id=reservation,
                    turn_id=turn_id,
                    created_at=self._now_utc(),
                    reserved_usd=_amount_text(estimate),
                )
            )
            if counted is not None:  # the same transaction, the same lock
                session.add(
                    AskUsageModel(
                        id=reservation, asked_by=counted.user_id, created_at=self._now_utc()
                    )
                )
            session.commit()
            return reservation
        except SpendCapReachedError:  # also the daily and the personal refusals (subclasses)
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed; the type name only
            if session is not None:
                with contextlib.suppress(Exception):
                    session.rollback()
            logger.warning("spend reservation refused: %s", type(exc).__name__)
            raise SpendLedgerUnavailableError("the spend ledger could not be written") from None
        finally:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()

    def settle(self, reservation_id: str, actual: Decimal) -> None:
        for attempt in range(_SETTLE_ATTEMPTS):
            session = self._session_factory()
            try:
                session.execute(
                    update(SpendLedgerModel)
                    .where(SpendLedgerModel.id == reservation_id)
                    .values(settled_usd=_amount_text(actual))
                )
                session.commit()
                return
            except Exception as exc:  # noqa: BLE001 - the estimate stays; never lose the answer
                with contextlib.suppress(Exception):
                    session.rollback()
                if attempt + 1 == _SETTLE_ATTEMPTS:
                    logger.warning("spend settlement not written: %s", type(exc).__name__)
            finally:
                with contextlib.suppress(Exception):
                    session.close()

    def end_turn(self, turn_id: str) -> None:
        """Nothing to do: the recorded turn and its ledger rows reconcile by id."""
        return None
