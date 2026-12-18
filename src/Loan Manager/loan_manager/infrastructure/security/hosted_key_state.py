"""The hosted key's rotation date, due date and reminder bookkeeping (lane KEYDUE, Q199).

The desktop counts 90 days from `rotation.json` beside its key file (`key_rotation`). A hosted
service keeps its key in Secret Manager and its ledger in Postgres, so the date lives in the
ledger: one row of `hosted_key_state` (Alembic 0015). Everything here works on a ledger that has
that table, which is a server database; a desktop SQLite ledger has none and every function says
"nothing" for it.

- The first hosted start writes the row (`ensure`): a ledger with no date counts from that day.
- `tools.rotate_server_key` calls `record_rotation`: the date moves to the day it ran.
- The due date is one year after the rotation (H-Q31). `stage_for` names the banner:
  `due_30` from 30 days before, `due_7`, `due_2`, and `overdue` once the due date has passed.
- The owner's reminder addresses (at most 5) are one encrypted value in that row. They are read
  (`addresses`) and changed (`set_addresses`) here only, and never reach a log line, a metric or
  an error body (rule 9).
- A reminder goes once per stage per due date: `claim_stage` takes the stage under a row lock
  before anything is sent, `release_stage` gives it back when the send failed.

Log lines carry fixed words, counts and stage names: never an address or a password.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import insert, inspect, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from loan_manager.infrastructure.database.models import HostedKeyStateModel
from loan_manager.infrastructure.security.key_provider import active_key_version

logger = logging.getLogger(__name__)

ROTATE_EVERY_DAYS = 365  # H-Q31: once a year
STAGES = ("due_30", "due_7", "due_2", "overdue")  # in the order they come
STAGE_DAYS = {"due_30": 30, "due_7": 7, "due_2": 2}
MAX_ADDRESSES = 5
MAX_ADDRESS_CHARS = 254
_ROW_ID = 1
_T = HostedKeyStateModel.__table__

# A plain address: no space, quote, comma, angle bracket or control character, so one value can
# never become a header line or a second recipient. A real mail server is the final judge.
_ADDRESS = re.compile(r"^[A-Za-z0-9._%+'\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+$")


class InvalidAddressesError(ValueError):
    """The list of addresses was refused. `code` is `too_many` or `invalid_address`; the message is
    the code and never names an address."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class HostedKeyState:
    rotated_on: date
    rotated_key_version: int
    reminders_due_on: date | None
    reminders_sent: tuple[str, ...]

    @property
    def due_on(self) -> date:
        return due_on_for(self.rotated_on)

    def stage(self, today: date) -> str | None:
        return stage_for(days_left(self.due_on, today))

    def sent_for_current_due_date(self) -> tuple[str, ...]:
        return self.reminders_sent if self.reminders_due_on == self.due_on else ()


# ---- the schedule (pure) ----------------------------------------------------------------------


def due_on_for(rotated_on: date) -> date:
    return rotated_on + timedelta(days=ROTATE_EVERY_DAYS)


def days_left(due_on: date, today: date) -> int:
    """Whole days from `today` to the due date: 0 on the due date itself, negative after it."""
    return (due_on - today).days


def stage_for(left: int) -> str | None:
    """The banner for `left` days to the due date: None more than 30 days out, `overdue` once the
    due date has passed (the day after it)."""
    if left < 0:
        return "overdue"
    if left <= STAGE_DAYS["due_2"]:
        return "due_2"
    if left <= STAGE_DAYS["due_7"]:
        return "due_7"
    if left <= STAGE_DAYS["due_30"]:
        return "due_30"
    return None


def stages_up_to(stage: str) -> tuple[str, ...]:
    """`stage` and every earlier one: a reminder for `due_7` makes `due_30` pointless."""
    return STAGES[: STAGES.index(stage) + 1]


def clean_addresses(addresses: Sequence[str]) -> list[str]:
    """The owner's list, checked: lower case, no duplicates, at most 5, each a plain address.
    Raises `InvalidAddressesError` (never naming one)."""
    seen: dict[str, None] = {}
    for raw in addresses:
        value = raw.strip().lower() if isinstance(raw, str) else ""
        if not value or len(value) > MAX_ADDRESS_CHARS or not _ADDRESS.match(value):
            raise InvalidAddressesError("invalid_address")
        seen.setdefault(value)
    if len(seen) > MAX_ADDRESSES:
        raise InvalidAddressesError("too_many")
    return list(seen)


# ---- the row ----------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def is_available(engine: Engine) -> bool:
    """True when the ledger has the table: a server database at Alembic 0015 or later. A desktop
    SQLite ledger never has it (0015 makes it on a server database only), so every function here
    answers "nothing" for it."""
    return _T.name in inspect(engine).get_table_names()


def _split(sent: str) -> tuple[str, ...]:
    return tuple(part for part in sent.split(",") if part in STAGES)


# Every read here but `addresses()` leaves the encrypted column out: `tools.rotate_server_key`
# runs with no active key ring (it re-encrypts with the ring it was given), and a read that
# decrypted the addresses would fail there.
_PLAIN = (
    _T.c.rotated_on,
    _T.c.rotated_key_version,
    _T.c.reminders_due_on,
    _T.c.reminders_sent,
)


def _state(row) -> HostedKeyState:
    return HostedKeyState(
        rotated_on=row.rotated_on,
        rotated_key_version=row.rotated_key_version,
        reminders_due_on=row.reminders_due_on,
        reminders_sent=_split(row.reminders_sent or ""),
    )


def read(engine: Engine) -> HostedKeyState | None:
    """The state, or None: not a server ledger, no table yet, or no row yet."""
    if not is_available(engine):
        return None
    with engine.connect() as conn:
        row = conn.execute(select(*_PLAIN).where(_T.c.id == _ROW_ID)).first()
    return None if row is None else _state(row)


def addresses(engine: Engine) -> tuple[str, ...]:
    """The owner's reminder addresses (decrypted: the process needs its key ring). Empty when
    there are none, no row or no table."""
    if not is_available(engine):
        return ()
    with engine.connect() as conn:
        # a Row is read by column NAME (`reminder_addresses_ct`)
        value = conn.execute(select(_T.c.reminder_addresses_ct).where(_T.c.id == _ROW_ID)).scalar()
    return tuple(value or ())


def ensure(engine: Engine, *, today: date, key_version: int) -> bool:
    """First hosted start: write the row so a ledger with no date counts from today. Leaves an
    existing row alone. True when it made the row."""
    if not is_available(engine):
        return False
    try:
        with engine.begin() as conn:
            if conn.execute(select(_T.c.id).where(_T.c.id == _ROW_ID)).first() is not None:
                return False
            conn.execute(
                insert(_T).values(
                    id=_ROW_ID,
                    rotated_on=today,
                    rotated_key_version=key_version,
                    reminders_sent="",
                    key_version=key_version,
                    updated_at=_now(),
                )
            )
    except IntegrityError:  # another start made it first
        return False
    logger.warning("hosted key date started: counting from this start")
    return True


def record_rotation(engine: Engine, *, today: date, key_version: int, rows_changed: int) -> bool:
    """`tools.rotate_server_key` ran: the key was rotated today. True when the date moved.

    The date moves when rows were re-encrypted or when the ledger was last rotated to another
    version. A second run that changes nothing leaves it alone, so checking again later never
    pushes the due date out. The reminders sent for the old due date are cleared (each stage
    goes once per due date). Without the table (an old ledger) nothing is written and False is
    returned; the caller says so."""
    if not is_available(engine):
        return False
    with engine.begin() as conn:
        row = conn.execute(
            select(*_PLAIN).where(_T.c.id == _ROW_ID).with_for_update()
        ).first()
        if row is None:
            conn.execute(
                insert(_T).values(
                    id=_ROW_ID,
                    rotated_on=today,
                    rotated_key_version=key_version,
                    reminders_sent="",
                    key_version=key_version,
                    updated_at=_now(),
                )
            )
            return True
        if rows_changed == 0 and row.rotated_key_version == key_version:
            return False
        conn.execute(
            update(_T)
            .where(_T.c.id == _ROW_ID)
            .values(
                rotated_on=today,
                rotated_key_version=key_version,
                reminders_due_on=None,
                reminders_sent="",
                updated_at=_now(),
            )
        )
    return True


# ---- the owner's addresses --------------------------------------------------------------------


def set_addresses(engine: Engine, addresses: Sequence[str], *, today: date) -> list[str]:
    """Replace the owner's list (already checked by `clean_addresses` here too). Returns what was
    stored. Starts the row when there is none. Raises `InvalidAddressesError`."""
    cleaned = clean_addresses(addresses)
    version = active_key_version()
    values = {
        "reminder_addresses_ct": cleaned or None,
        "key_version": version,
        "updated_at": _now(),
    }
    with engine.begin() as conn:
        done = conn.execute(update(_T).where(_T.c.id == _ROW_ID).values(**values))
        if done.rowcount == 0:
            conn.execute(
                insert(_T).values(
                    id=_ROW_ID,
                    rotated_on=today,
                    rotated_key_version=version,
                    reminders_sent="",
                    **values,
                )
            )
    return cleaned


# ---- once per stage per due date --------------------------------------------------------------


def claim_stage(engine: Engine, *, stage: str, today: date) -> tuple[date, str] | None:
    """Take `stage` (and every earlier one) for the current due date, under the row's lock. Returns
    what to hand to `release_stage` if the send fails, or None when the stage was already taken
    (a retry, a second call, a parallel call): nothing may be sent then."""
    if not is_available(engine):
        return None
    with engine.begin() as conn:
        row = conn.execute(
            select(*_PLAIN).where(_T.c.id == _ROW_ID).with_for_update()
        ).first()
        if row is None:
            return None
        state = _state(row)
        if stage in state.sent_for_current_due_date():
            return None
        due = state.due_on
        taken = ",".join(stages_up_to(stage))
        conn.execute(
            update(_T)
            .where(_T.c.id == _ROW_ID)
            .values(reminders_due_on=due, reminders_sent=taken, updated_at=_now())
        )
        before = ",".join(state.sent_for_current_due_date())
    return due, before


def release_stage(engine: Engine, *, claimed: tuple[date, str], stage: str) -> None:
    """The send failed: give the stage back so the next call tries again (only if nothing else
    has moved the row since)."""
    due, before = claimed
    with engine.begin() as conn:
        row = conn.execute(
            select(*_PLAIN).where(_T.c.id == _ROW_ID).with_for_update()
        ).first()
        if row is None or row.reminders_due_on != due:
            return
        if row.reminders_sent != ",".join(stages_up_to(stage)):
            return
        conn.execute(
            update(_T)
            .where(_T.c.id == _ROW_ID)
            .values(reminders_sent=before, updated_at=_now())
        )
