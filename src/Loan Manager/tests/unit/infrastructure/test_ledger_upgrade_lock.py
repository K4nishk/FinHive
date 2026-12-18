"""#111: the upgrade lock (`alembic_migrations.ledger_upgrade_lock`) and what start-up says when
it cannot be had. The two-process proof is `tests/integration/test_startup_upgrade_race.py`."""

from __future__ import annotations

import errno
import threading
import time

import pytest
from loan_manager.container import Container
from loan_manager.infrastructure import alembic_migrations, file_lock
from loan_manager.infrastructure.alembic_migrations import (
    LedgerUpgradeBusyError,
    ledger_upgrade_lock,
)
from loan_manager.infrastructure.database.session import DatabaseSession, create_sqlite_engine
from sqlalchemy import create_engine

pytestmark = pytest.mark.sqlite_only("the upgrade lock is a file beside the ledger file")


@pytest.fixture
def engine(tmp_path):
    eng = create_sqlite_engine(tmp_path / "ledger.db")
    yield eng
    eng.dispose()


def _hold_in_another_thread(engine, release: threading.Event) -> threading.Thread:
    """Another thread takes the lock and keeps it until `release` is set (a lock file is held
    per open handle, so a thread of this process contends like another process would)."""
    taken = threading.Event()

    def holder() -> None:
        with ledger_upgrade_lock(engine):
            taken.set()
            release.wait(10)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert taken.wait(5), "the holder never got the lock"
    return thread


def test_the_lock_is_a_file_next_to_the_ledger(engine, tmp_path):
    with ledger_upgrade_lock(engine):
        assert (tmp_path / "ledger.db.upgrade-lock").exists()


def test_a_ledger_in_memory_takes_no_lock_and_makes_no_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://")

    with ledger_upgrade_lock(engine):
        pass

    assert list(tmp_path.iterdir()) == []


def test_a_second_asker_waits_for_the_first_then_goes_on(engine):
    release = threading.Event()
    holder = _hold_in_another_thread(engine, release)
    got_it = threading.Event()

    def waiter() -> None:
        with ledger_upgrade_lock(engine, wait_seconds=10):
            got_it.set()

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    assert not got_it.wait(0.3), "the second asker went in while the first held the lock"
    release.set()
    holder.join(5)
    assert got_it.wait(5), "the second asker never got the lock after the first let go"
    thread.join(5)


def test_a_process_that_waits_too_long_refuses_after_about_the_wait(engine):
    release = threading.Event()
    holder = _hold_in_another_thread(engine, release)
    started = time.monotonic()
    try:
        with pytest.raises(LedgerUpgradeBusyError), ledger_upgrade_lock(engine, wait_seconds=0.3):
            pass  # pragma: no cover - never reached
        waited = time.monotonic() - started
    finally:
        release.set()
        holder.join(5)

    assert 0.25 <= waited < 3


def test_the_busy_error_is_a_fixed_sentence_with_no_path_and_no_cause(engine, tmp_path):
    release = threading.Event()
    holder = _hold_in_another_thread(engine, release)
    try:
        with pytest.raises(LedgerUpgradeBusyError) as busy, ledger_upgrade_lock(
            engine, wait_seconds=0.1
        ):
            pass  # pragma: no cover
    finally:
        release.set()
        holder.join(5)

    text = str(busy.value)
    assert text == "another Loan Manager is still bringing the ledger up to date"
    assert str(tmp_path) not in text
    assert busy.value.__cause__ is None and busy.value.__suppress_context__


def test_the_thread_that_holds_the_lock_may_ask_again_without_waiting(engine):
    with ledger_upgrade_lock(engine, wait_seconds=0.1):
        with ledger_upgrade_lock(engine, wait_seconds=0.1):  # upgrade_ledger -> upgrade_to_head
            pass
        # still held after the inner one ends: another thread is still kept out
        with pytest.raises(LedgerUpgradeBusyError):
            outcome: list[BaseException] = []

            def other() -> None:
                try:
                    with ledger_upgrade_lock(engine, wait_seconds=0.1):
                        pass
                except BaseException as exc:  # noqa: BLE001 - handed to the asserting thread
                    outcome.append(exc)

            thread = threading.Thread(target=other)
            thread.start()
            thread.join(5)
            raise outcome[0]


def test_the_lock_is_free_again_after_an_error_inside_it(engine):
    with pytest.raises(ZeroDivisionError), ledger_upgrade_lock(engine):
        1 / 0  # noqa: B018

    with ledger_upgrade_lock(engine, wait_seconds=0.1):
        pass  # no wait, no refusal


def test_upgrade_ledger_refuses_with_the_busy_error_when_another_process_is_upgrading(
    engine, monkeypatch
):
    monkeypatch.setattr(DatabaseSession, "_engine", engine)
    monkeypatch.setattr(alembic_migrations, "UPGRADE_LOCK_WAIT_SECONDS", 0.2)
    release = threading.Event()
    holder = _hold_in_another_thread(engine, release)
    try:
        with pytest.raises(LedgerUpgradeBusyError):
            Container().upgrade_ledger()
    finally:
        release.set()
        holder.join(5)


def test_upgrade_ledger_still_works_once_the_lock_is_free(engine, monkeypatch):
    monkeypatch.setattr(DatabaseSession, "_engine", engine)

    Container().upgrade_ledger()
    Container().upgrade_ledger()  # a second start: nothing pending, nothing to wait for


# ---- fix cycle (Opus review S2): only "held" counts as busy ------------------------------------


@pytest.mark.parametrize("code", [errno.ENOLCK, errno.EOPNOTSUPP, errno.EBADF, errno.EIO])
def test_a_lock_error_that_is_not_held_fails_at_once_and_is_not_called_busy(
    engine, monkeypatch, code
):
    def broken(handle):
        raise OSError(code, "no lock daemon at /Users/x/loans.db")

    monkeypatch.setattr(file_lock, "try_lock", broken)
    started = time.monotonic()

    with pytest.raises(Exception) as raised, ledger_upgrade_lock(engine, wait_seconds=30):
        pass  # pragma: no cover

    assert not isinstance(raised.value, LedgerUpgradeBusyError), "called busy"
    assert isinstance(raised.value, OSError) and raised.value.errno == code
    assert time.monotonic() - started < 2  # not the 30 s wait


@pytest.mark.parametrize("code", [errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES])
def test_a_held_lock_error_is_waited_for_and_then_called_busy(engine, monkeypatch, code):
    def held(handle):
        raise OSError(code, "held")

    monkeypatch.setattr(file_lock, "try_lock", held)

    with pytest.raises(LedgerUpgradeBusyError), ledger_upgrade_lock(engine, wait_seconds=0.2):
        pass  # pragma: no cover


def test_the_first_wait_for_a_held_lock_is_logged_once(engine, monkeypatch, caplog):
    def held(handle):
        raise OSError(errno.EAGAIN, "held")

    monkeypatch.setattr(file_lock, "try_lock", held)
    with caplog.at_level("WARNING"), pytest.raises(LedgerUpgradeBusyError), ledger_upgrade_lock(
        engine, wait_seconds=0.3
    ):
        pass  # pragma: no cover

    waits = [r for r in caplog.records if "waiting up to" in r.getMessage()]
    assert len(waits) == 1
