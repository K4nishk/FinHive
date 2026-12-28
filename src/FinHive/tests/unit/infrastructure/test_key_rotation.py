"""Lane W-ACCT: rotating the master encryption key (Q139 to Q143, Q146, Q147, Q149, Q151).

`key_rotation.rotate` backs the ledger up, adds a new master to the key file (the old ones stay:
they read the backups made before), makes it the current one, re-encrypts every encrypted
column and blind index in one write-locked transaction under the #111 upgrade lock, then rotates
the web sign-in key. `at_start_up` finishes a rotation that was cut off and rotates when 90 days
have passed. A key set in the environment is never rotated.

Every test builds a throwaway ledger in `tmp_path` with the real ORM models.
"""

from __future__ import annotations

import base64
import logging
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from finhive_app.infrastructure import file_lock
from finhive_app.infrastructure.database.models import (
    AgentTurnModel,
    Base,
    PanEventModel,
    PersonPanModel,
    ReportModel,
    ReportRecordModel,
    ReportSetupModel,
    SecurityHistoryModel,
    SecurityModel,
)
from finhive_app.infrastructure.database.session import create_sqlite_engine
from finhive_app.infrastructure.security import key_provider, key_rotation
from finhive_app.infrastructure.security.key_provider import (
    load_or_create_keys,
    set_active_key_ring,
)
from sqlalchemy.orm import Session

from finhive.db.blind_index import compute_blind_index
from finhive.db.encryption import DecryptionError, decrypt_field
from finhive.db.keys import KeyRing

TODAY = date(2026, 12, 15)
NAMES = ("asha rao", "group one", "dev kumar", "dep group")
WHEN = datetime(2026, 12, 1, 9, 0)


class _Ledger:
    """A ledger written under the key file's ring, and the calls `rotate` takes."""

    def __init__(self, tmp_path: Path) -> None:
        self.db = tmp_path / "data" / "finhive.db"
        self.db.parent.mkdir(parents=True)
        self.key_file = tmp_path / "data" / "encryption" / "master_key.key"
        self.ring = load_or_create_keys(env={}, key_file=self.key_file, db_paths=[self.db])
        set_active_key_ring(self.ring)
        self.engine = create_sqlite_engine(self.db)
        Base.metadata.create_all(self.engine)
        _write_rows(self.engine)
        self.calls: list[str] = []
        self.adopted: list[KeyRing] = []
        self.backups: list[Path] = []

    def backup(self) -> Path:
        self.calls.append("backup")
        target = self.db.with_name(f"backup-{len(self.backups)}.db")
        source = sqlite3.connect(self.db)
        dest = sqlite3.connect(target)
        try:
            source.backup(dest)
        finally:
            dest.close()
            source.close()
        self.backups.append(target)
        return target

    def adopt(self, ring: KeyRing) -> None:
        self.calls.append("adopt")
        self.adopted.append(ring)
        set_active_key_ring(ring)

    def signing(self) -> None:
        self.calls.append("signing")

    def rotate(self, **overrides):
        kwargs = dict(
            engine=self.engine,
            key_file=self.key_file,
            backup=self.backup,
            env={},
            today=TODAY,
            others_alive=lambda: False,
            adopt_ring=self.adopt,
            after=self.signing,
        )
        kwargs.update(overrides)
        return key_rotation.rotate(**kwargs)

    def start_up(self, ring: KeyRing, today: date = TODAY, **overrides):
        kwargs = dict(
            engine=self.engine,
            key_file=self.key_file,
            ring=ring,
            backup=self.backup,
            env={},
            today=today,
            others_alive=lambda: False,
            adopt_ring=self.adopt,
            after=self.signing,
        )
        kwargs.update(overrides)
        return key_rotation.at_start_up(**kwargs)

    def file_ring(self) -> KeyRing:
        return load_or_create_keys(env={}, key_file=self.key_file, db_paths=[self.db])

    def close(self) -> None:
        self.engine.dispose()


@pytest.fixture
def ledger(tmp_path):
    made = _Ledger(tmp_path)
    yield made
    made.close()


def _write_rows(engine) -> None:
    borrower, group, depositor, dep_group = NAMES
    with Session(engine) as s:
        common = dict(
            reference_id="2612-0001",
            borrower_name=borrower,
            borrower_group=group,
            depositor_name=depositor,
            depositor_group=dep_group,
            amount=150000,
            giving_date=date(2026, 12, 1),
        )
        s.add(
            SecurityModel(
                **common, status="Active", is_active=True, created_at=WHEN, updated_at=WHEN
            )
        )
        s.add(SecurityHistoryModel(**common, archived_at=WHEN))
        s.add(
            ReportModel(
                report_id="R-1", report_mode="extend", user_request="extend asha by a month",
                created_at=WHEN, updated_at=WHEN,
            )
        )
        s.flush()
        s.add(
            ReportRecordModel(
                report_id="R-1", borrower_group=group, borrower_name=borrower,
                depositor_name=depositor, depositor_group=dep_group, amount=150000,
                extension_period=1, extension_period_unit="month",
                interest_rate=Decimal("1.50"), commission_rate=Decimal("0.50"),
                interest_amount=Decimal("2250.00"), commission_amount=Decimal("750.00"),
                tds_amount=Decimal("225.00"), chq_amount=Decimal("1500.00"),
            )
        )
        s.add(
            AgentTurnModel(
                id="t-1", conversation_id="c-1", user_message="who owes the most",
                react_trace={"steps": ["lookup"]}, latency_ms=5, key_version=1, created_at=WHEN,
                prompt_version="p1", outcome="answered", step_count=1, eval_scores={"ok": 1},
            )
        )
        s.add(PersonPanModel(name=borrower, pan="ABCPD1234E", key_version=1))
        s.add(
            PanEventModel(
                at=WHEN, person_id=1, action="added", user_id="u", name=borrower, key_version=1
            )
        )
        s.add(ReportSetupModel(
            list_name="deposits", name=borrower, mode="Daily", interest_rate="12",
            commission_rate="0.15", commission_per="month", period=90, unit="days", tds=True,
            key_version=1,
        ))
        s.commit()


def _encrypted_cells(db: Path):
    """(table, column, blob, row's key_version or None, bidx or None) for every encrypted cell."""
    conn = sqlite3.connect(db)
    try:
        out = []
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]  # noqa: S608
            for col in (c for c in cols if c.endswith("_ct")):
                base = col[: -len("_ct")]
                bidx = f"{base}_bidx" if f"{base}_bidx" in cols else "NULL"
                version = "key_version" if "key_version" in cols else "NULL"
                sql = f"SELECT {col}, {version}, {bidx} FROM {table} WHERE {col} IS NOT NULL"  # noqa: S608
                for blob, row_version, index in conn.execute(sql):
                    out.append((table, base, blob, row_version, index))
        return out
    finally:
        conn.close()


def _master_values(key_file: Path) -> list[str]:
    text = key_file.read_text(encoding="utf-8")
    return [
        line.split("=", 1)[1]
        for line in text.splitlines()
        if line.startswith("FINHIVE_MASTER_KEY_V")
    ]


def _assert_all_under(db: Path, ring: KeyRing, version: int) -> None:
    cells = _encrypted_cells(db)
    tables = {t for t, *_ in cells}
    assert tables == {
        "securities", "security_history", "reports", "report_records", "agent_turns", "person_pans",
        "pan_events", "report_setups",
    }
    for table, base, blob, row_version, index in cells:
        plain = decrypt_field(blob, ring.key_data(version))  # raises if under another key
        for other in (v for v in ring.masters if v != version):
            with pytest.raises(DecryptionError):
                decrypt_field(blob, ring.key_data(other))
        if row_version is not None:
            assert row_version == version, (table, base)
        if index is not None:
            assert index == compute_blind_index(plain, ring.key_index(version), column=base)


def _orm_values(engine) -> tuple:
    with Session(engine) as s:
        security = s.query(SecurityModel).one()
        record = s.query(ReportRecordModel).one()
        report = s.query(ReportModel).one()
        turn = s.query(AgentTurnModel).one()
        return (
            security.borrower_name,
            security.borrower_group,
            security.depositor_name,
            security.depositor_group,
            security.amount,
            record.chq_amount,
            report.user_request,
            turn.user_message,
            turn.react_trace,
            turn.eval_scores,
            s.query(PersonPanModel).one().pan,
            s.query(PanEventModel).one().name,
        )


EXPECTED = (
    *NAMES, 150000, Decimal("1500.00"), "extend asha by a month", "who owes the most",
    {"steps": ["lookup"]}, {"ok": 1}, "ABCPD1234E", NAMES[0],
)


# ---- rotate ---------------------------------------------------------------------------------


def test_rotate_re_encrypts_every_column_and_index_under_the_new_key(ledger):
    old_master = _master_values(ledger.key_file)
    assert ledger.rotate() == 2
    ring = ledger.file_ring()
    assert ring.current_version == 2 and sorted(ring.masters) == [1, 2]
    assert _master_values(ledger.key_file)[0] == old_master[0]  # the old one stays
    _assert_all_under(ledger.db, ring, 2)
    # Only the NEW master is needed to read the ledger now.
    set_active_key_ring(KeyRing(current_version=2, masters={2: ring.masters[2]}))
    assert _orm_values(ledger.engine) == EXPECTED


def test_rotate_backs_up_first_then_adopts_the_ring_before_re_encrypting(ledger, monkeypatch):
    seen = []
    real = key_rotation.reencrypt

    def spy(engine, ring):
        seen.append(("reencrypt", ring.current_version, list(ledger.calls)))
        return real(engine, ring)

    monkeypatch.setattr(key_rotation, "reencrypt", spy)
    ledger.rotate()
    assert seen == [("reencrypt", 2, ["backup", "adopt"])]
    assert ledger.calls == ["backup", "adopt", "signing"]
    assert ledger.adopted[0].current_version == 2


def test_the_backup_made_before_rotating_still_opens_with_the_new_key_file(ledger):
    ledger.rotate()
    (before,) = ledger.backups
    ring = load_or_create_keys(env={}, key_file=ledger.key_file, db_paths=[before])
    _assert_all_under(before, ring, 1)


def test_rotation_holds_the_upgrade_lock_while_it_re_encrypts(ledger, monkeypatch):
    real = key_rotation.reencrypt
    held = []

    def probe(engine, ring):
        with open(f"{ledger.db}.upgrade-lock", "a+b") as handle:  # noqa: PTH123
            try:
                file_lock.try_lock(handle)
            except OSError as exc:
                held.append(exc.errno in file_lock.HELD_ERRNOS)
            else:
                file_lock.unlock(handle)
                held.append(False)
        return real(engine, ring)

    monkeypatch.setattr(key_rotation, "reencrypt", probe)
    ledger.rotate()
    assert held == [True]


def test_a_failed_backup_stops_the_rotation_before_anything_changes(ledger):
    before = ledger.key_file.read_bytes()

    def broken():
        raise OSError("disk full")

    with pytest.raises(key_rotation.RotationRefused) as refused:
        ledger.rotate(backup=broken)
    assert refused.value.code == "backup_failed"
    assert ledger.key_file.read_bytes() == before
    _assert_all_under(ledger.db, ledger.file_ring(), 1)
    assert ledger.calls == []


def test_a_key_from_the_environment_is_never_rotated(ledger):
    before = ledger.key_file.read_bytes()
    env = {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": _master_values(ledger.key_file)[0]}
    with pytest.raises(key_rotation.RotationRefused) as refused:
        ledger.rotate(env=env)
    assert refused.value.code == "key_from_environment"
    assert ledger.key_file.read_bytes() == before
    assert ledger.calls == []


def test_rotation_refuses_while_another_finhive_is_open(ledger):
    before = ledger.key_file.read_bytes()
    with pytest.raises(key_rotation.RotationRefused) as refused:
        ledger.rotate(others_alive=lambda: True)
    assert refused.value.code == "another_finhive_open"
    assert ledger.key_file.read_bytes() == before
    assert ledger.calls == []


def test_a_second_rotation_adds_a_third_key_and_keeps_both_older_ones(ledger):
    ledger.rotate()
    assert ledger.rotate(today=TODAY + timedelta(days=1)) == 3
    ring = ledger.file_ring()
    assert sorted(ring.masters) == [1, 2, 3]
    _assert_all_under(ledger.db, ring, 3)


def test_no_key_material_or_ledger_value_reaches_the_log(ledger, caplog):
    caplog.set_level(logging.DEBUG)
    ledger.rotate()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "key rotated to v2" in logged
    for secret in _master_values(ledger.key_file):
        assert secret not in logged
        assert base64.b64decode(secret).hex() not in logged
    for value in (*NAMES, "150000", "extend asha"):
        assert value not in logged


# ---- a rotation cut off half way ------------------------------------------------------------


def test_an_interrupted_rotation_still_reads_and_the_next_start_finishes_it(ledger, monkeypatch):
    def crash(engine, ring):
        raise KeyboardInterrupt  # the power went: nothing after the key file was written ran

    monkeypatch.setattr(key_rotation, "reencrypt", crash)
    with pytest.raises(KeyboardInterrupt):
        ledger.rotate()
    monkeypatch.undo()

    ring = ledger.file_ring()  # what the next start loads: {1, 2}, current 2
    assert ring.current_version == 2
    _assert_all_under(ledger.db, ring, 1)  # nothing was re-encrypted ...
    set_active_key_ring(ring)
    assert _orm_values(ledger.engine) == EXPECTED  # ... and everything still reads

    ledger.calls.clear()
    assert ledger.start_up(ring) == "finished"
    _assert_all_under(ledger.db, ring, 2)
    # Finishing makes no new key and no backup; it does rotate the sign-in key, a step the
    # cut-off rotation never reached.
    assert ledger.calls == ["signing"]


def test_a_rotation_cut_off_before_the_state_file_is_also_finished(ledger, monkeypatch):
    def crash(path, state):
        raise KeyboardInterrupt

    ledger.start_up(ledger.ring)  # the first start writes the state file (version 1)
    monkeypatch.setattr(key_rotation, "_save_state", crash)
    with pytest.raises(KeyboardInterrupt):
        ledger.rotate()
    monkeypatch.undo()
    ring = ledger.file_ring()
    assert ledger.start_up(ring) == "finished"
    _assert_all_under(ledger.db, ring, 2)


def test_a_re_encryption_that_fails_after_the_key_moved_is_refused_as_pending(
    ledger, monkeypatch, caplog
):
    """Review N2: the key file holds v2 once the re-encryption runs, so a failure there is not
    "not rotated": it is `reencrypt_pending`, and the next start finishes it."""

    def boom(engine, ring):
        raise RuntimeError("disk I/O error")

    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(key_rotation, "reencrypt", boom)
    with pytest.raises(key_rotation.RotationRefused) as refused:
        ledger.rotate()
    assert refused.value.code == "reencrypt_pending"
    assert ledger.file_ring().current_version == 2
    assert "disk I/O error" not in caplog.text
    assert "signing" not in ledger.calls  # the sign-in key waits for the finish
    monkeypatch.undo()
    assert ledger.start_up(ledger.file_ring()) == "finished"
    _assert_all_under(ledger.db, ledger.file_ring(), 2)


def test_a_start_up_rotation_whose_re_encryption_fails_is_reported_failed(
    ledger, monkeypatch, caplog
):
    ledger.start_up(ledger.ring)

    def boom(engine, ring):
        raise RuntimeError("disk I/O error")

    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(key_rotation, "reencrypt", boom)
    late = TODAY + timedelta(days=120)
    assert ledger.start_up(ledger.ring, today=late) == "failed"
    assert "key rotation failed at start-up (reencrypt_pending)" in caplog.text
    assert "rotation skipped" not in caplog.text


def test_a_failed_re_encryption_changes_no_row(ledger, monkeypatch):
    from finhive.db import encryption

    real = encryption.encrypt_field
    calls = {"n": 0}

    def flaky(plaintext, key):
        calls["n"] += 1
        if calls["n"] == 5:
            raise RuntimeError("boom")
        return real(plaintext, key)

    monkeypatch.setattr(key_rotation, "encrypt_field", flaky)
    with pytest.raises(RuntimeError):
        ledger.rotate()
    _assert_all_under(ledger.db, ledger.file_ring(), 1)


# ---- start-up ----------------------------------------------------------------------------------


def test_the_first_start_records_today_and_rotates_nothing(ledger):
    assert ledger.start_up(ledger.ring) == "nothing"
    status = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=1)
    assert status.rotated_on is None
    assert status.due_on == TODAY + timedelta(days=90)
    assert ledger.calls == []


def test_a_start_ninety_days_later_rotates_after_a_backup(ledger):
    ledger.start_up(ledger.ring)
    assert ledger.start_up(ledger.ring, today=TODAY + timedelta(days=89)) == "nothing"
    assert ledger.calls == []
    assert ledger.start_up(ledger.ring, today=TODAY + timedelta(days=90)) == "rotated"
    assert ledger.calls == ["backup", "adopt", "signing"]
    _assert_all_under(ledger.db, ledger.file_ring(), 2)
    status = key_rotation.status(
        key_file=ledger.key_file, env={}, today=TODAY + timedelta(days=90), version=2
    )
    assert status.rotated_on == TODAY + timedelta(days=90)
    assert status.due_on == TODAY + timedelta(days=180)


def test_a_start_up_rotation_that_fails_never_stops_the_start(ledger, caplog):
    ledger.start_up(ledger.ring)

    def broken():
        raise OSError("disk full")

    caplog.set_level(logging.WARNING)
    late = TODAY + timedelta(days=120)
    assert ledger.start_up(ledger.ring, today=late, backup=broken) == "skipped"
    assert "rotation skipped: backup failed" in caplog.text
    assert ledger.file_ring().current_version == 1
    status = key_rotation.status(key_file=ledger.key_file, env={}, today=late, version=1)
    assert status.banner == "overdue"


def test_start_up_with_a_key_from_the_environment_does_nothing(ledger):
    env = {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": _master_values(ledger.key_file)[0]}
    assert ledger.start_up(ledger.ring, env=env, today=TODAY + timedelta(days=400)) == "environment"
    assert ledger.calls == []


# ---- status and banners ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days_after", "banner"),
    [(0, None), (75, None), (76, "due_soon"), (89, "due_soon"), (90, "overdue"), (200, "overdue")],
)
def test_the_banner_shows_from_fourteen_days_before_and_when_overdue(ledger, days_after, banner):
    ledger.start_up(ledger.ring)
    status = key_rotation.status(
        key_file=ledger.key_file, env={}, today=TODAY + timedelta(days=days_after), version=1
    )
    assert status.banner == banner
    assert status.source == "file"


def test_a_key_from_the_environment_shows_its_own_banner_and_no_due_date(ledger):
    env = {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": _master_values(ledger.key_file)[0]}
    status = key_rotation.status(key_file=ledger.key_file, env=env, today=TODAY, version=1)
    assert (status.source, status.banner, status.due_on) == ("environment", "environment", None)
    assert key_rotation.ENVIRONMENT_BANNER == "Your key is set in .env"


def test_recording_a_backup_export_shows_in_the_status(ledger):
    key_rotation.record_backup_export(ledger.key_file, TODAY)
    status = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=1)
    assert status.backup_exported_on == TODAY


def test_a_rotation_asks_for_a_fresh_key_backup_until_one_is_saved(ledger):
    """Q149, Q183 (review N4): after each rotation a banner asks for a fresh key backup (the old
    one lacks the new key). A download alone does not clear it: only the owner's "I wrote down
    the 6 words" does. The next rotation asks again."""
    key_rotation.record_backup_saved(ledger.key_file)
    before = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=1)
    assert before.backup_due is False
    ledger.rotate()
    after = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=2)
    assert after.backup_due is True
    key_rotation.record_backup_export(ledger.key_file, TODAY)
    downloaded = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=2)
    assert downloaded.backup_due is True  # the owner may not have the words yet
    key_rotation.record_backup_saved(ledger.key_file)
    saved = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=2)
    assert saved.backup_due is False
    ledger.rotate(today=TODAY + timedelta(days=1))
    again = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=3)
    assert again.backup_due is True


def test_the_status_says_when_the_last_backup_is_for_an_older_key(ledger):
    """By the key's version, not the day: a rotation and a backup can share one day."""

    def old(version: int) -> bool:
        status = key_rotation.status(
            key_file=ledger.key_file, env={}, today=TODAY, version=version
        )
        return status.backup_outdated

    assert old(1) is False  # no backup at all
    key_rotation.record_backup_export(ledger.key_file, TODAY, version=1)
    assert old(1) is False
    ledger.rotate()
    assert old(2) is True
    key_rotation.record_backup_export(ledger.key_file, TODAY, version=2)
    assert old(2) is False  # the words may not be saved yet, but the file is for this key


@pytest.mark.parametrize(
    ("exported", "due", "old"),
    [
        (TODAY - timedelta(days=1), True, True),
        (TODAY - timedelta(days=1), False, True),
        (TODAY, True, True),  # the same day: not confirmed since the rotation, so not trusted
        (TODAY, False, False),
        (TODAY + timedelta(days=1), True, False),
    ],
)
def test_a_backup_recorded_before_versions_were_kept_is_judged_by_its_day(
    ledger, exported, due, old
):
    state = {
        "version": 2,
        "reencrypted": True,
        "rotated_on": TODAY.isoformat(),
        "backup_exported_on": exported.isoformat(),
        "backup_due": due,
    }
    key_rotation._save_state(key_rotation._state_path(ledger.key_file), state)
    status = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=2)
    assert status.backup_outdated is old


def test_a_rotation_finished_at_start_up_also_asks_for_a_fresh_key_backup(ledger, monkeypatch):
    def crash(path, state):
        raise KeyboardInterrupt  # cut off before rotation.json heard of version 2

    ledger.start_up(ledger.ring)
    key_rotation.record_backup_export(ledger.key_file, TODAY)  # a backup of version 1 only
    monkeypatch.setattr(key_rotation, "_save_state", crash)
    with pytest.raises(KeyboardInterrupt):
        ledger.rotate()
    monkeypatch.undo()
    assert ledger.start_up(ledger.file_ring()) == "finished"
    status = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=2)
    assert status.backup_due is True


def test_no_backup_is_asked_for_before_any_rotation_or_for_a_key_from_the_environment(ledger):
    ledger.start_up(ledger.ring)
    status = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=1)
    assert status.backup_due is False
    ledger.rotate()
    env = {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": _master_values(ledger.key_file)[0]}
    from_env = key_rotation.status(key_file=ledger.key_file, env=env, today=TODAY, version=1)
    assert from_env.backup_due is False  # the app cannot export a key it does not keep


def test_the_audit_lines_use_the_owner_accepted_words(ledger, caplog):
    """Q150: "key rotated to v2" and "rotation skipped: backup failed", values never."""
    caplog.set_level(logging.INFO)

    def broken():
        raise OSError("disk full")

    with pytest.raises(key_rotation.RotationRefused):
        ledger.rotate(backup=broken)
    assert "rotation skipped: backup failed" in caplog.text
    assert "disk full" not in caplog.text
    caplog.clear()
    ledger.rotate()
    assert "key rotated to v2" in caplog.text


def test_a_row_an_old_ring_wrote_after_the_rotation_still_reads_and_moves_next_time(ledger):
    """The brief's "second process holding the old ring": single instance (Q160) refuses that
    process, and rotation refuses while one is open (Q146). Defence in depth: should a process
    with only the old key write after a rotation, the new key file (which keeps the old master)
    still reads that row, and the next re-encryption moves it to the current key."""
    old_ring = ledger.ring
    ledger.rotate()
    set_active_key_ring(old_ring)  # the other process: it loaded the key file before
    with Session(ledger.engine) as s:  # it cannot read the moved rows; it can still add one
        s.add(
            SecurityModel(
                reference_id="2612-0002", borrower_name="late writer", borrower_group="g2",
                depositor_name="d2", depositor_group="dg2", amount=5000,
                giving_date=date(2026, 12, 2), status="Active", is_active=True,
                created_at=WHEN, updated_at=WHEN,
            )
        )
        s.commit()
    new_ring = ledger.file_ring()
    set_active_key_ring(new_ring)
    with Session(ledger.engine) as s:
        late = s.query(SecurityModel).filter_by(reference_id="2612-0002").one()
        assert (late.borrower_name, late.amount) == ("late writer", 5000)
    assert key_rotation.reencrypt(ledger.engine, new_ring) == 1
    _assert_all_under(ledger.db, new_ring, 2)


def test_a_key_moved_from_env_into_the_key_file_by_hand_is_then_rotated(ledger):
    """`docs/security/key-rotation.md`, "A key set in .env": the owner copies the `.env` lines
    into the key file (an `export ` prefix and quotes allowed) and removes them from `.env`.
    FinHive then reads that file, shows it as its own and rotates it."""
    env = {
        "FINHIVE_KEY_VERSION": "1",
        "FINHIVE_MASTER_KEY_V1": _master_values(ledger.key_file)[0],
    }
    ledger.key_file.unlink()
    ledger.key_file.write_text(
        "".join(f'export {name}="{value}"\n' for name, value in env.items()), encoding="utf-8"
    )
    ring = ledger.file_ring()  # env={}: the lines are gone from .env
    assert ring.current_version == 1
    status = key_rotation.status(key_file=ledger.key_file, env={}, today=TODAY, version=1)
    assert status.source == "file"
    assert ledger.rotate() == 2
    _assert_all_under(ledger.db, ledger.file_ring(), 2)


def test_the_new_key_file_is_restricted_before_it_replaces_the_old(ledger, monkeypatch):
    seen = []
    real = key_provider.windows_acl.restrict_to_current_user

    def spy(target, *, directory):
        seen.append((Path(target).name, directory, ledger.key_file.read_bytes()))
        return real(target, directory=directory)

    monkeypatch.setattr(key_provider.windows_acl, "restrict_to_current_user", spy)
    before = ledger.key_file.read_bytes()
    ledger.rotate()
    temp = [s for s in seen if not s[1] and s[0] != ledger.key_file.name]
    assert temp, seen
    assert all(content == before for _, _, content in temp)  # restricted while the old was live
