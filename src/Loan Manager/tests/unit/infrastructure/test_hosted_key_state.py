"""Lane KEYDUE (Q199): the hosted key's due date, banner stage and reminder bookkeeping.

The table (`hosted_key_state`, Alembic 0015) is a server database's. Here it is made by hand in a
throwaway SQLite file, so the date and bookkeeping logic runs everywhere and fast; the migration,
row-level security and the first-start rule on a real Postgres are in
tests/integration/test_hosted_key_state_on_postgres.py. No mail is sent: the sender is a fake.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

import pytest
from loan_manager.infrastructure.database.models import HostedBase, HostedKeyStateModel
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.security import hosted_key_state as hks
from loan_manager.infrastructure.security import key_reminders, key_rotation
from sqlalchemy import select, text

ROTATED = date(2026, 1, 1)
DUE = ROTATED + timedelta(days=365)  # 2027-01-01
A1, A2 = "owner@example.org", "client.finance@example.org"


@pytest.fixture
def engine(tmp_path):
    eng = create_sqlite_engine(tmp_path / "ledger.db")
    HostedBase.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture
def started(engine):
    """The ledger's row, made on ROTATED, as the first hosted start makes it."""
    assert hks.ensure(engine, today=ROTATED, key_version=1)
    return engine


class FakeSender:
    """Records what it was asked to send; nothing leaves the process."""

    def __init__(self, *, fail: Exception | None = None, accepted: int | None = None) -> None:
        self.sent: list[tuple[tuple[str, ...], str, str]] = []
        self._fail = fail
        self._accepted = accepted

    def send(self, recipients, subject, body) -> int:
        if self._fail is not None:
            raise self._fail
        self.sent.append((tuple(recipients), subject, body))
        return len(recipients) if self._accepted is None else self._accepted


def _on(day_offset_from_due: int) -> date:
    return DUE + timedelta(days=day_offset_from_due)


# ---- the schedule -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("left", "stage"),
    [
        (365, None),
        (31, None),
        (30, "due_30"),
        (8, "due_30"),
        (7, "due_7"),
        (3, "due_7"),
        (2, "due_2"),
        (0, "due_2"),
        (-1, "overdue"),
        (-400, "overdue"),
    ],
)
def test_the_banner_stage_for_each_number_of_days_left(left, stage) -> None:
    assert hks.stage_for(left) == stage


def test_the_due_date_is_a_year_after_the_rotation_and_the_countdown_counts_to_it() -> None:
    assert hks.due_on_for(ROTATED) == date(2027, 1, 1)
    assert hks.days_left(DUE, DUE) == 0
    assert hks.days_left(DUE, DUE - timedelta(days=30)) == 30
    assert hks.days_left(DUE, DUE + timedelta(days=1)) == -1


# ---- the first hosted start -------------------------------------------------------------------


def test_the_first_hosted_start_counts_from_that_day_and_a_later_start_leaves_it(engine) -> None:
    assert hks.read(engine) is None
    assert hks.ensure(engine, today=ROTATED, key_version=1) is True
    assert hks.ensure(engine, today=ROTATED + timedelta(days=200), key_version=2) is False
    state = hks.read(engine)
    assert state is not None
    assert (state.rotated_on, state.rotated_key_version) == (ROTATED, 1)
    assert state.due_on == DUE


def test_a_ledger_without_the_table_has_no_state_and_nothing_is_written(tmp_path) -> None:
    desktop = create_sqlite_engine(tmp_path / "desktop.db")  # no HostedBase table, as on a desktop
    try:
        assert hks.is_available(desktop) is False
        assert hks.read(desktop) is None
        assert hks.ensure(desktop, today=ROTATED, key_version=1) is False
        assert hks.record_rotation(desktop, today=ROTATED, key_version=2, rows_changed=9) is False
        assert hks.claim_stage(desktop, stage="due_30", today=ROTATED) is None
    finally:
        desktop.dispose()


# ---- the status the Account page reads --------------------------------------------------------


def _status(state, today, *, env=None):
    return key_rotation.status(
        key_file=__import__("pathlib").Path("nowhere") / "master_key.key",
        env=env if env is not None else {"FINHIVE_MASTER_KEY_V1": "x"},
        today=today,
        version=1,
        hosted=state,
    )


@pytest.mark.parametrize(
    ("offset", "banner", "left"),
    [(-60, None, 60), (-30, "due_30", 30), (-7, "due_7", 7), (-2, "due_2", 2), (1, "overdue", -1)],
)
def test_a_hosted_key_reports_its_date_countdown_and_banner(started, offset, banner, left) -> None:
    status = _status(hks.read(started), _on(offset))
    assert (status.rotated_on, status.due_on) == (ROTATED, DUE)
    assert (status.banner, status.days_left) == (banner, left)
    assert status.hosted is True and status.source == "environment"


def test_a_key_from_the_environment_without_a_hosted_row_still_says_dot_env() -> None:
    status = _status(None, date(2026, 6, 1))  # a SQLite ledger, or a start before the row
    assert status.banner == "environment"
    assert (status.rotated_on, status.due_on, status.days_left) == (None, None, None)
    assert status.hosted is False


def test_the_desktop_key_file_status_is_unchanged_by_a_hosted_row(started, tmp_path) -> None:
    key_file = tmp_path / "master_key.key"
    desktop = key_rotation.status(
        key_file=key_file, env={}, today=date(2026, 6, 1), version=1, hosted=hks.read(started)
    )
    assert desktop.source == "file" and desktop.hosted is False and desktop.days_left is None
    assert desktop.due_on == date(2026, 6, 1) + timedelta(days=90)  # the desktop's 90 days


# ---- a rotation moves the date ----------------------------------------------------------------


def test_a_rotation_that_moved_rows_sets_the_date_and_clears_the_reminders(started) -> None:
    claimed = hks.claim_stage(started, stage="due_7", today=_on(-7))
    assert claimed is not None
    later = ROTATED + timedelta(days=360)
    assert hks.record_rotation(started, today=later, key_version=2, rows_changed=12) is True
    state = hks.read(started)
    assert (state.rotated_on, state.rotated_key_version) == (later, 2)
    assert state.due_on == later + timedelta(days=365)
    assert state.reminders_sent == () and state.reminders_due_on is None


def test_a_second_run_that_changes_nothing_does_not_push_the_due_date_out(started) -> None:
    hks.record_rotation(started, today=ROTATED + timedelta(days=360), key_version=2, rows_changed=3)
    again = hks.record_rotation(
        started, today=ROTATED + timedelta(days=380), key_version=2, rows_changed=0
    )
    assert again is False
    assert hks.read(started).rotated_on == ROTATED + timedelta(days=360)


def test_a_run_to_a_new_version_with_no_rows_still_records_the_date(started) -> None:
    # an empty ledger: nothing to re-encrypt, but the key did move to version 2
    assert hks.record_rotation(started, today=_on(-5), key_version=2, rows_changed=0) is True
    assert hks.read(started).rotated_on == _on(-5)


def test_a_rotation_on_a_ledger_with_no_row_makes_the_row(engine) -> None:
    assert hks.record_rotation(engine, today=ROTATED, key_version=2, rows_changed=4) is True
    assert hks.read(engine).due_on == DUE


# ---- the owner's addresses --------------------------------------------------------------------


def test_the_owner_can_list_the_addresses_lowercased_without_duplicates(started) -> None:
    stored = hks.set_addresses(started, [" Owner@Example.org", A2, A1], today=ROTATED)
    assert stored == [A1, A2]
    assert hks.addresses(started) == (A1, A2)
    assert hks.set_addresses(started, [], today=ROTATED) == []
    assert hks.addresses(started) == ()


def test_the_addresses_are_encrypted_in_the_table(started) -> None:
    hks.set_addresses(started, [A1, A2], today=ROTATED)
    with started.connect() as conn:
        raw = conn.execute(text("SELECT reminder_addresses_ct FROM hosted_key_state")).scalar()
    assert isinstance(raw, bytes)
    assert b"example.org" not in raw and b"owner" not in raw


def test_the_stored_list_is_stamped_with_the_key_version_it_is_under(started) -> None:
    hks.set_addresses(started, [A1], today=ROTATED)
    with started.connect() as conn:
        version = conn.execute(select(HostedKeyStateModel.__table__.c.key_version)).scalar()
    assert version == 1  # the conftest ring is version 1


def test_a_sixth_address_is_refused_and_the_list_stays(started) -> None:
    hks.set_addresses(started, [A1], today=ROTATED)
    six = [f"person{n}@example.org" for n in range(6)]
    with pytest.raises(hks.InvalidAddressesError) as refused:
        hks.set_addresses(started, six, today=ROTATED)
    assert refused.value.code == "too_many"
    assert "person0" not in str(refused.value)
    assert hks.addresses(started) == (A1,)
    assert hks.set_addresses(started, six[:5], today=ROTATED) == six[:5]  # five is fine


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "no-at-sign",
        "a@b",
        "two words@example.org",
        "a@example.org, b@example.org",
        "<a@example.org>",
        "a@example.org\r\nBcc: x@example.org",
        "a@@example.org",
        "x" * 250 + "@example.org",
    ],
)
def test_a_bad_address_is_refused_without_naming_it(started, bad) -> None:
    with pytest.raises(hks.InvalidAddressesError) as refused:
        hks.set_addresses(started, [A1, bad], today=ROTATED)
    assert refused.value.code == "invalid_address"
    assert bad.strip()[:6] not in str(refused.value) or bad.strip() == ""
    assert hks.addresses(started) == ()


# ---- once per stage per due date --------------------------------------------------------------


def test_a_stage_is_taken_once_and_a_second_claim_gets_nothing(started) -> None:
    assert hks.claim_stage(started, stage="due_30", today=_on(-30)) is not None
    assert hks.claim_stage(started, stage="due_30", today=_on(-30)) is None
    assert hks.read(started).reminders_sent == ("due_30",)


def test_a_later_stage_takes_the_earlier_ones_with_it(started) -> None:
    assert hks.claim_stage(started, stage="due_7", today=_on(-7)) is not None
    assert hks.read(started).reminders_sent == ("due_30", "due_7")
    assert hks.claim_stage(started, stage="due_30", today=_on(-7)) is None


def test_a_released_stage_can_be_taken_again(started) -> None:
    claimed = hks.claim_stage(started, stage="due_2", today=_on(-2))
    hks.release_stage(started, claimed=claimed, stage="due_2")
    assert hks.read(started).reminders_sent == ()
    assert hks.claim_stage(started, stage="due_2", today=_on(-2)) is not None


def test_the_reminders_of_an_old_due_date_do_not_count_for_the_new_one(started) -> None:
    hks.claim_stage(started, stage="overdue", today=_on(5))
    hks.record_rotation(started, today=_on(5), key_version=2, rows_changed=1)
    assert hks.read(started).sent_for_current_due_date() == ()


# ---- the daily check, with a fake sender ------------------------------------------------------


def _check(engine, day, sender):
    return key_reminders.send_due(engine, today=day, sender=sender)


def test_each_reminder_goes_once_at_30_7_2_days_and_when_overdue(started) -> None:
    hks.set_addresses(started, [A1, A2], today=ROTATED)
    fake = FakeSender()
    outcomes = []
    for offset in (-90, -31, -30, -29, -8, -7, -6, -3, -2, -1, 0, 1, 2, 30):
        outcomes.append(_check(started, _on(offset), fake))
    assert outcomes == [
        "not_due", "not_due", "sent", "already_sent", "already_sent", "sent", "already_sent",
        "already_sent", "sent", "already_sent", "already_sent", "sent", "already_sent",
        "already_sent",
    ]
    assert len(fake.sent) == 4
    subjects = [s for _, s, _ in fake.sent]
    assert "30 days" in subjects[0] and "7 days" in subjects[1] and "2 days" in subjects[2]
    assert "overdue" in subjects[3]


def test_a_second_call_on_the_same_day_sends_nothing_more(started) -> None:
    hks.set_addresses(started, [A1], today=ROTATED)
    fake = FakeSender()
    assert _check(started, _on(-7), fake) == "sent"
    assert _check(started, _on(-7), fake) == "already_sent"
    assert len(fake.sent) == 1


def test_a_first_call_late_in_the_window_sends_only_the_stage_it_is_in(started) -> None:
    hks.set_addresses(started, [A1], today=ROTATED)
    fake = FakeSender()
    assert _check(started, _on(-5), fake) == "sent"
    assert len(fake.sent) == 1 and "5 days" in fake.sent[0][1]
    assert _check(started, _on(-2), fake) == "sent"  # due_2 is still to come
    assert len(fake.sent) == 2


def test_the_mail_goes_to_every_address_and_holds_no_ledger_data(started) -> None:
    hks.set_addresses(started, [A1, A2], today=ROTATED)
    fake = FakeSender()
    _check(started, _on(-7), fake)
    recipients, subject, body = fake.sent[0]
    assert recipients == (A1, A2)
    assert "01 Jan 2027" in body and "7 days" in body
    assert 'docs/security/key-rotation.md, section "A hosted ledger"' in body
    assert A1 not in body and A2 not in body  # no address inside the message either


def test_nothing_is_sent_and_nothing_is_taken_without_a_password(started, caplog) -> None:
    hks.set_addresses(started, [A1], today=ROTATED)
    with caplog.at_level(logging.INFO):
        assert _check(started, _on(-7), None) == "no_password"
    assert hks.read(started).reminders_sent == ()  # the stage stays open for later
    fake = FakeSender()
    assert _check(started, _on(-7), fake) == "sent"  # the password arrives: it goes


def test_nothing_is_sent_without_addresses(started) -> None:
    fake = FakeSender()
    assert _check(started, _on(-7), fake) == "no_addresses"
    assert fake.sent == [] and hks.read(started).reminders_sent == ()


def test_a_ledger_without_a_row_sends_nothing(engine) -> None:
    fake = FakeSender()
    assert _check(engine, _on(-7), fake) == "no_state"
    assert fake.sent == []


def test_a_failed_send_is_logged_as_a_code_only_and_tried_again_next_call(
    started, caplog
) -> None:
    hks.set_addresses(started, [A1, A2], today=ROTATED)
    broken = FakeSender(fail=RuntimeError(f"cannot reach server for {A1}"))
    with caplog.at_level(logging.DEBUG):
        assert _check(started, _on(-7), broken) == "failed"
    log = caplog.text
    assert A1 not in log and A2 not in log and "cannot reach" not in log
    assert "due_7" in log
    assert hks.read(started).reminders_sent == ()
    good = FakeSender()
    assert _check(started, _on(-6), good) == "sent"  # still due_7 the next day


def test_a_send_that_reaches_nobody_counts_as_failed(started) -> None:
    hks.set_addresses(started, [A1], today=ROTATED)
    assert _check(started, _on(-7), FakeSender(accepted=0)) == "failed"
    assert hks.read(started).reminders_sent == ()


def test_an_overdue_notice_says_how_many_days_late() -> None:
    subject, body = key_reminders.subject_and_body("overdue", DUE, -3)
    assert "overdue" in subject and "3 days overdue" in body
    due_today = key_reminders.subject_and_body("due_2", DUE, 0)
    assert "today" in due_today[0]


# ---- Q203: a new address is waiting until its code is entered --------------------------------

NOW = __import__("datetime").datetime(2026, 12, 18, 9, 0, 0)


def test_a_new_address_waits_and_only_a_confirmed_one_gets_a_reminder(started) -> None:
    stored, codes = hks.replace_addresses(started, [A1, A2], today=ROTATED, now=NOW)
    assert stored == [A1, A2] and set(codes) == {A1, A2}
    assert hks.waiting_addresses(started) == (A1, A2) and hks.confirmed_addresses(started) == ()
    assert _check(started, _on(-7), FakeSender()) == "no_addresses"
    assert hks.confirm(started, A1, codes[A1], now=NOW + timedelta(minutes=5))
    sender = FakeSender()
    assert _check(started, _on(-7), sender) == "sent"
    assert sender.sent[0][0] == (A1,)  # the confirmed one only


def test_a_code_is_single_use_expires_and_is_stored_as_a_hash(started) -> None:
    _, codes = hks.replace_addresses(started, [A1], today=ROTATED, now=NOW)
    code = codes[A1]
    stored = hks._entries(started)[0]
    assert len(stored["h"]) == 64 and code not in repr(stored)
    late = NOW + timedelta(hours=hks.CONFIRM_VALID_HOURS, seconds=1)
    assert not hks.confirm(started, A1, code, now=late)  # expired
    assert hks.confirm(started, A1, code.lower(), now=NOW + timedelta(hours=23))  # case-blind
    assert not hks.confirm(started, A1, code, now=NOW)  # used: single use
    assert "h" not in hks._entries(started)[0]


def test_five_wrong_tries_void_the_code_and_a_resend_makes_a_fresh_one(started) -> None:
    _, codes = hks.replace_addresses(started, [A1], today=ROTATED, now=NOW)
    for _ in range(hks.CONFIRM_MAX_TRIES):
        assert not hks.confirm(started, A1, "WRONGWRO", now=NOW)
    assert not hks.confirm(started, A1, codes[A1], now=NOW)
    assert hks.reissue(started, A1, now=NOW + timedelta(seconds=30)) == ("too_soon", None)
    outcome, fresh = hks.reissue(started, A1, now=NOW + timedelta(seconds=61))
    assert outcome == "ok" and fresh and fresh != codes[A1]
    assert hks.confirm(started, A1, fresh, now=NOW + timedelta(seconds=62))
    assert hks.reissue(started, A1, now=NOW)[0] == "confirmed"
    assert hks.reissue(started, "nobody@example.org", now=NOW)[0] == "unknown"


def test_a_plain_string_from_before_q203_counts_as_confirmed(started) -> None:
    with started.begin() as conn:
        conn.execute(text("UPDATE hosted_key_state SET reminder_addresses_ct = NULL"))
    hks.set_addresses(started, [A1], today=ROTATED)  # the tools' way: stored as confirmed
    assert hks.confirmed_addresses(started) == (A1,) and hks.waiting_addresses(started) == ()


def test_the_confirmation_email_names_the_code_and_when_it_stops_and_carries_no_link() -> None:
    subject, body = key_reminders.confirmation_subject_and_body("ABCD2345")
    assert "confirm" in subject and "    ABCD2345" in body
    assert "24 hours" in body and "http" not in body
