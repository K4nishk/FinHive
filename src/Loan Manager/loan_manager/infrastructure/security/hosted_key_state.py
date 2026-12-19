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
  (`addresses`) and changed (`replace_addresses`) here only, and never reach a log line, a metric
  or an error body (rule 9).
- Q203: a NEW address is "waiting for confirmation" until its owner proves they can read the
  mailbox. `replace_addresses` makes an 8-character code for each new address (the caller emails
  it); `confirm` accepts the code once, within 24 hours and 5 tries; `reissue` makes a new code
  (at most one a minute). The code is stored as a SHA-256 hash, inside the same encrypted value as
  the address, so nothing needs a new column. Only confirmed addresses get a reminder
  (`confirmed_addresses`). An address saved before Q203 (a plain string in the value) counts as
  confirmed: the owner typed it and reminders to it already went.
- A reminder goes once per stage per due date: `claim_stage` takes the stage under a row lock
  before anything is sent, `release_stage` gives it back when the send failed.

Log lines carry fixed words, counts and stage names: never an address or a password.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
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
CONFIRM_VALID_HOURS = 24  # a confirmation code works for this long after it was made
CONFIRM_MAX_TRIES = 5  # wrong guesses before the code is void (the owner asks for a new one)
RESEND_MIN_SECONDS = 60  # one new code per address a minute
CODE_LENGTH = 8
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0, O, 1, I or L: read out loud or typed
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
    """Every address on the owner's list, confirmed or waiting (decrypted: the process needs its
    key ring). Empty when there are none, no row or no table."""
    return tuple(e["a"] for e in _entries(engine))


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
    """Store the list with every address CONFIRMED (no code, no email). The API never calls this
    (it uses `replace_addresses`); it is for the tools and the tests that need a ready list.
    Returns what was stored. Starts the row when there is none. Raises `InvalidAddressesError`."""
    cleaned = clean_addresses(addresses)
    version = active_key_version()
    values = {
        "reminder_addresses_ct": [{"a": a, "ok": True} for a in cleaned] or None,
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


# ---- confirming an address (Q203) ----------------------------------------------------------------
# One entry of the stored value is a dict: `a` the address, `ok` confirmed, `h` the code's hash,
# `x` when the code stops working (ISO, UTC), `n` wrong tries, `s` when it was made (ISO, UTC).
# A plain string is an address from before Q203 and counts as confirmed.


def _iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat()


def _code_hash(address: str, code: str) -> str:
    return hashlib.sha256(f"{address}\n{code.strip().upper()}".encode()).hexdigest()


def _new_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(CODE_LENGTH))


def _entry(raw) -> dict:
    return {"a": raw, "ok": True} if isinstance(raw, str) else dict(raw)


def _with_code(entry: dict, now: datetime) -> tuple[dict, str]:
    code = _new_code()
    entry = {
        "a": entry["a"],
        "ok": False,
        "h": _code_hash(entry["a"], code),
        "x": _iso(now + timedelta(hours=CONFIRM_VALID_HOURS)),
        "n": 0,
        "s": _iso(now),
    }
    return entry, code


def _entries(engine: Engine) -> list[dict]:
    if not is_available(engine):
        return []
    with engine.connect() as conn:
        value = conn.execute(select(_T.c.reminder_addresses_ct).where(_T.c.id == _ROW_ID)).scalar()
    return [_entry(raw) for raw in (value or ())]


def confirmed_addresses(engine: Engine) -> tuple[str, ...]:
    """The addresses that get a reminder: confirmed ones only."""
    return tuple(e["a"] for e in _entries(engine) if e.get("ok"))


def waiting_addresses(engine: Engine) -> tuple[str, ...]:
    """The addresses still waiting for their code."""
    return tuple(e["a"] for e in _entries(engine) if not e.get("ok"))


def _store(conn, entries: list[dict]) -> None:
    conn.execute(
        update(_T)
        .where(_T.c.id == _ROW_ID)
        .values(
            reminder_addresses_ct=entries or None,
            key_version=active_key_version(),
            updated_at=_now(),
        )
    )


def _locked(conn) -> list[dict] | None:
    """The stored entries under the row's lock, or None when there is no row."""
    row = conn.execute(
        select(_T.c.id, _T.c.reminder_addresses_ct).where(_T.c.id == _ROW_ID).with_for_update()
    ).first()
    return None if row is None else [_entry(raw) for raw in (row.reminder_addresses_ct or ())]


def replace_addresses(
    engine: Engine, addresses: Sequence[str], *, today: date, now: datetime | None = None
) -> tuple[list[str], dict[str, str]]:
    """The owner's new list (checked by `clean_addresses`). An address already on the list keeps
    its state; a NEW one is stored as waiting, with a code that is returned here and never stored
    in the clear. Returns (the cleaned list, {new address: code}). Raises
    `InvalidAddressesError`."""
    cleaned = clean_addresses(addresses)
    now = now or _now()
    codes: dict[str, str] = {}
    with engine.begin() as conn:
        current = _locked(conn)
        by_address = {e["a"]: e for e in current or []}
        entries = []
        for address in cleaned:
            if address in by_address:
                entries.append(by_address[address])
                continue
            entry, codes[address] = _with_code({"a": address}, now)
            entries.append(entry)
        if current is None:
            version = active_key_version()
            conn.execute(
                insert(_T).values(
                    id=_ROW_ID,
                    rotated_on=today,
                    rotated_key_version=version,
                    reminders_sent="",
                    reminder_addresses_ct=entries or None,
                    key_version=version,
                    updated_at=_now(),
                )
            )
        else:
            _store(conn, entries)
    return cleaned, codes


def confirm(engine: Engine, address: str, code: str, *, now: datetime | None = None) -> bool:
    """Accept `code` for `address`: True once, and the code is gone. False for a wrong code, an
    expired one, a void one (5 wrong tries) or an address that is not waiting; a wrong code counts
    as a try. The reason is not said (the owner asks for a new code in every case)."""
    now = now or _now()
    address = address.strip().lower()
    with engine.begin() as conn:
        entries = _locked(conn)
        if entries is None:
            return False
        for index, entry in enumerate(entries):
            if entry["a"] != address or entry.get("ok"):
                continue
            stored, expires = entry.get("h"), entry.get("x")
            if not stored or not expires or now > datetime.fromisoformat(expires):
                return False
            if hmac.compare_digest(stored, _code_hash(address, code)):
                entries[index] = {"a": address, "ok": True}
                _store(conn, entries)
                return True
            tries = int(entry.get("n", 0)) + 1
            entries[index] = {**entry, "n": tries}
            if tries >= CONFIRM_MAX_TRIES:
                # void: needs a new code, and `s` stays so a new one is still one a minute
                entries[index] = {"a": address, "ok": False, "s": entry.get("s")}
            _store(conn, entries)
            return False
    return False


def reissue(
    engine: Engine, address: str, *, now: datetime | None = None
) -> tuple[str, str | None]:
    """A new code for a waiting address (the old one stops working). Returns (outcome, code):
    `ok` with the code, `unknown` (not on the list), `confirmed` (nothing to do) or `too_soon`
    (one a minute)."""
    now = now or _now()
    address = address.strip().lower()
    with engine.begin() as conn:
        entries = _locked(conn)
        for index, entry in enumerate(entries or []):
            if entry["a"] != address:
                continue
            if entry.get("ok"):
                return "confirmed", None
            made = entry.get("s")
            if made and (now - datetime.fromisoformat(made)).total_seconds() < RESEND_MIN_SECONDS:
                return "too_soon", None
            entries[index], code = _with_code(entry, now)
            _store(conn, entries)
            return "ok", code
    return "unknown", None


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
