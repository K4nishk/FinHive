"""Lane W-ACCT, decision Q160: one FinHive process at a time.

Each process (the desktop or the web service) holds a slot file in `<data>/.open/` for its whole
life, locked with `infrastructure.file_lock`. A second process finds a live slot and refuses
before it touches the ledger; a slot left by a crashed process is not locked any more, so it is
cleared and never blocks. Two handles in one test process stand in for two processes: an OS file
lock taken through one open file is refused through another (`flock` locks belong to the open
file, `msvcrt.locking` to the handle).

The Windows branch of `file_lock` (msvcrt) is run on every platform against a fake `msvcrt`
(rule 19): `sys.platform` reads `win32`, and the fake answers EACCES, or EDEADLK as `msvcrt`
does after its ten retries, for a region another handle holds.
"""

from __future__ import annotations

import errno
import sys
import types

import pytest
from loan_manager.infrastructure import file_lock, single_instance
from loan_manager.infrastructure.single_instance import (
    ALREADY_OPEN,
    AlreadyOpenError,
    claim,
)

pytestmark = pytest.mark.sqlite_only("the single-instance slot is a lock file in the data folder")


def _slots(folder):
    return sorted(p.name for p in (folder / ".open").glob("slot-*.lock"))


def test_a_first_process_holds_one_slot_for_its_life(tmp_path):
    slot = claim(tmp_path)
    try:
        assert _slots(tmp_path) == [slot.path.name]
        assert slot.path.name.startswith("slot-")
    finally:
        slot.release()


def test_a_second_process_is_refused_with_the_owner_accepted_sentence(tmp_path):
    first = claim(tmp_path)
    try:
        with pytest.raises(AlreadyOpenError) as refused:
            claim(tmp_path)
        assert str(refused.value) == ALREADY_OPEN == "FinHive is already open."
        assert _slots(tmp_path) == [first.path.name]  # the refused one left no slot behind
    finally:
        first.release()


def test_a_released_slot_lets_the_next_process_start(tmp_path):
    claim(tmp_path).release()
    assert _slots(tmp_path) == []
    second = claim(tmp_path)
    second.release()


def test_a_crashed_holders_stale_slot_is_cleared_and_never_blocks(tmp_path):
    folder = tmp_path / ".open"
    folder.mkdir()
    stale = folder / "slot-4242-deadbeef.lock"
    stale.write_bytes(b"")  # a file nobody holds a lock on: its process is gone

    slot = claim(tmp_path)
    try:
        assert not stale.exists()
        assert _slots(tmp_path) == [slot.path.name]
    finally:
        slot.release()


def test_others_alive_sees_a_live_slot_and_not_a_stale_one(tmp_path):
    mine = claim(tmp_path)
    try:
        assert mine.others_alive() is False
        (tmp_path / ".open" / "slot-1-stale.lock").write_bytes(b"")
        assert mine.others_alive() is False  # stale: lockable, so nobody holds it
        # A live one (claimed behind the gate's back, as a CLI or an older build could do).
        live = (tmp_path / ".open" / "slot-2-live.lock").open("a+b")
        try:
            file_lock.try_lock(live)
            assert mine.others_alive() is True
        finally:
            live.close()
    finally:
        mine.release()


def test_a_lock_failure_that_is_not_held_is_raised_not_read_as_already_open(
    tmp_path, monkeypatch
):
    def broken(handle):
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(file_lock, "try_lock", broken)
    with pytest.raises(OSError) as raised:
        claim(tmp_path)
    assert not isinstance(raised.value, AlreadyOpenError)
    assert raised.value.errno == errno.ENOLCK


def test_a_gate_held_past_its_wait_reads_as_already_open(tmp_path):
    (tmp_path / ".open").mkdir()
    gate = (tmp_path / ".open" / ".gate").open("a+b")
    try:
        file_lock.try_lock(gate)  # another process is in the middle of claiming
        with pytest.raises(AlreadyOpenError):
            claim(tmp_path, gate_wait=0.05)
    finally:
        gate.close()


def test_the_process_slot_is_claimed_once_and_released_at_the_end(tmp_path):
    slot = single_instance.claim_for_process(tmp_path)
    try:
        assert single_instance.claim_for_process(tmp_path) is slot
        assert single_instance.process_slot() is slot
    finally:
        single_instance.release_for_process()
    assert single_instance.process_slot() is None
    assert _slots(tmp_path) == []


# ---- the Windows branch, faked (rule 19) ------------------------------------------------------


class _FakeMsvcrt(types.ModuleType):
    """`msvcrt.locking` for byte 0 of a file, shared by every handle of this test process."""

    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self, busy_errno: int) -> None:
        super().__init__("msvcrt")
        self.busy_errno = busy_errno
        self.held: dict[str, int] = {}  # path -> fd of the handle that holds it
        self.paths: dict[int, str] = {}

    def track(self, handle) -> None:
        self.paths[handle.fileno()] = handle.name

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        assert nbytes == 1
        path = self.paths[fd]
        if mode == self.LK_NBLCK:
            if self.held.get(path, fd) != fd:
                raise OSError(self.busy_errno, "Permission denied")
            self.held[path] = fd
        elif mode == self.LK_UNLCK and self.held.get(path) == fd:
            del self.held[path]


@pytest.fixture(params=[errno.EACCES, errno.EDEADLK], ids=["EACCES", "EDEADLK"])
def windows(request, monkeypatch):
    fake = _FakeMsvcrt(request.param)
    real_open = single_instance._open

    def tracked_open(path):
        handle = real_open(path)
        fake.track(handle)
        return handle

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(single_instance, "_open", tracked_open)
    # What `file_lock` builds on Windows: EDEADLK is "held" there too.
    windows_held = frozenset(file_lock.HELD_ERRNOS | {errno.EDEADLK})
    monkeypatch.setattr(file_lock, "HELD_ERRNOS", windows_held)
    return fake


def test_windows_a_second_process_is_refused(tmp_path, windows):
    first = claim(tmp_path)
    try:
        assert windows.held  # the msvcrt branch took the lock
        with pytest.raises(AlreadyOpenError):
            claim(tmp_path)
    finally:
        first.release()
    assert not windows.held


def test_windows_a_stale_slot_is_cleared_and_never_blocks(tmp_path, windows):
    (tmp_path / ".open").mkdir()
    stale = tmp_path / ".open" / "slot-9-0badf00d.lock"
    stale.write_bytes(b"")
    slot = claim(tmp_path)
    try:
        assert not stale.exists()
    finally:
        slot.release()


def test_windows_a_stale_slot_that_cannot_be_deleted_still_does_not_block(
    tmp_path, windows, monkeypatch
):
    """Windows refuses to delete a file another program (an antivirus scan) has open."""
    (tmp_path / ".open").mkdir()
    stale = tmp_path / ".open" / "slot-9-0badf00d.lock"
    stale.write_bytes(b"")
    real_unlink = single_instance.Path.unlink

    def refuse_stale(self, missing_ok=False):
        if self.name == stale.name:
            raise PermissionError(errno.EACCES, "in use")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(single_instance.Path, "unlink", refuse_stale)
    slot = claim(tmp_path)
    try:
        assert stale.exists()
        assert slot.others_alive() is False
    finally:
        slot.release()
