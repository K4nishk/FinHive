"""Review N7: the cross-process file lock primitives are public (`infrastructure.file_lock`), so the
upgrade lock, the backup lock and lane W-ACCT's per-process slot file (Q160) share one
implementation. The two-process proofs are in `tests/integration`."""
from __future__ import annotations

import errno

import pytest
from loan_manager.infrastructure import file_lock


def test_a_second_handle_cannot_take_a_held_lock_and_the_error_says_held(tmp_path):
    path = tmp_path / "x.lock"
    with open(path, "a+b") as first, open(path, "a+b") as second:  # noqa: PTH123
        file_lock.try_lock(first)
        with pytest.raises(OSError) as busy:
            file_lock.try_lock(second)
        assert busy.value.errno in file_lock.HELD_ERRNOS
        file_lock.unlock(first)
        file_lock.try_lock(second)  # free again once the first lets go
        file_lock.unlock(second)


def test_the_lock_is_dropped_when_the_handle_closes(tmp_path):
    path = tmp_path / "x.lock"
    with open(path, "a+b") as first:  # noqa: PTH123
        file_lock.try_lock(first)
    with open(path, "a+b") as second:  # noqa: PTH123
        file_lock.try_lock(second)  # the OS dropped the first with its handle
        file_lock.unlock(second)


def test_the_held_errnos_are_the_ones_that_mean_another_process_has_it():
    assert {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES} <= file_lock.HELD_ERRNOS
    assert errno.ENOLCK not in file_lock.HELD_ERRNOS  # no lock daemon: waiting cannot help
