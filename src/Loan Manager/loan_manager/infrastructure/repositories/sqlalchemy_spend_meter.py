"""Month-to-date cloud spend, and the reservation that holds the cap (lane F #74,
lane S #85).

What counts toward the cap this month:
- every `spend_ledger` row: the real cost once the call has settled, else the
  estimate reserved before it was sent;
- every recorded turn (`agent_turns.cost_usd`) that has NO ledger row, which is
  all the turns recorded before the ledger existed. A turn that has ledger rows
  is counted from them, so it is never counted twice.

`reserve` is also where the daily call cap (Q21) is enforced: each reservation IS one
request sent to a cloud model, so the day's requests are the day's ledger rows, counted
under the same write lock and written in the same transaction. The day is the IST
calendar day (midnight Asia/Kolkata), by the meter's own clock.

`reserve` is the one place the cap is enforced. It takes a write lock on the
shared ledger, adds up the month, and only then writes its reservation, so two
turns in two processes (the desktop and the API) cannot both spend the same
headroom. SQLite: `BEGIN IMMEDIATE`, issued by the engine's `begin` event when the
session asks for it (`session.py`, no raw SQL here). PostgreSQL: a transaction-scoped
advisory lock. Any failure to read or write the ledger refuses the call (fail towards
spending less); it is never read as "nothing spent".

Reads only plaintext columns (`cost_usd`, `created_at`, `id`), in their own
sessions; it never touches an encrypted column or `agent_turns.partly_unpriced`.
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
    SpendCapReachedError,
    SpendLedgerUnavailableError,
    ist_day_window_utc,
)
from loan_manager.infrastructure.database.models import AgentTurnModel, SpendLedgerModel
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
    ) -> None:
        self._session_factory = session_factory
        self._now = now

    def _month_start(self) -> datetime:
        return self._now().replace(
            day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None
        )

    def _spent(self, session: Session, *, with_ledger: bool = True) -> Decimal:
        month_start = self._month_start()
        recorded = select(AgentTurnModel.cost_usd).where(
            AgentTurnModel.created_at >= month_start,
            AgentTurnModel.cost_usd.is_not(None),
        )
        total = Decimal(0)
        if with_ledger:
            recorded = recorded.where(
                AgentTurnModel.id.not_in(select(SpendLedgerModel.turn_id))
            )
            total += _sum(
                session.execute(
                    select(
                        func.coalesce(SpendLedgerModel.settled_usd, SpendLedgerModel.reserved_usd)
                    ).where(SpendLedgerModel.created_at >= month_start)
                ).scalars()
            )
        return total + _sum(session.execute(recorded).scalars())

    # -- SpendMeter ----------------------------------------------------------

    def month_to_date_usd(self) -> Decimal:
        session = self._session_factory()
        try:
            try:
                return self._spent(session)
            except (OperationalError, ProgrammingError):
                # The ledger table is not there yet (the ledger has not been
                # migrated): the recorded turns are all there is to count. A
                # reservation, below, still refuses.
                session.rollback()
                return self._spent(session, with_ledger=False)
        finally:
            with contextlib.suppress(Exception):
                session.close()

    def recorded_usd(self) -> Decimal:
        # A turn's ledger rows are the same spend as its recorded row, never an
        # addition to it, so the one figure serves both.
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
        start, end = ist_day_window_utc(self._now())
        return int(
            session.execute(
                select(func.count())
                .select_from(SpendLedgerModel)
                .where(SpendLedgerModel.created_at >= start, SpendLedgerModel.created_at < end)
            ).scalar_one()
        )

    def reserve(
        self, turn_id: str, estimate: Decimal, cap: Decimal, daily_cap: int | None = None
    ) -> str:
        session: Session | None = None
        try:
            session = self._session_factory()
            self._take_write_lock(session)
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
                    created_at=self._now().replace(tzinfo=None),
                    reserved_usd=_amount_text(estimate),
                )
            )
            session.commit()
            return reservation
        except SpendCapReachedError:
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
