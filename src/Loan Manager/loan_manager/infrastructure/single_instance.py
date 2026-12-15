"""One FinHive process at a time (lane W-ACCT, decision Q160; reverses Q125's "may run together").

Each FinHive process (the desktop, or the web service) holds a slot file for its whole life:
`<data>/.open/slot-<pid>-<random>.lock`, locked with the operating system's file lock
(`infrastructure.file_lock`, the primitive behind the #111 upgrade lock and the backup lock).
The OS drops the lock when the process ends, a crash included, so a slot left behind is only a
file: the next start finds it unlocked, deletes it and goes on. A stale slot never blocks.

Claiming runs behind a short gate (`.open/.gate`, the same lock) so two processes starting at the
same moment cannot both see "nobody else" and both go on: one claims, the other then sees a live
slot and refuses with `AlreadyOpenError` ("FinHive is already open."). The refusal happens before
the caller opens the ledger, the key or the log, so the second process changes nothing.

One exclusive lock per slot file: `msvcrt.locking` has no shared mode. `others_alive()` is the
guard key rotation keeps from Q146: under single instance it should always be False.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import threading
import time
from pathlib import Path
from typing import IO

from loan_manager.infrastructure import file_lock

ALREADY_OPEN = "FinHive is already open."
SLOT_FOLDER = ".open"
GATE_NAME = ".gate"
GATE_WAIT_SECONDS = 10.0  # a claim takes milliseconds; a gate held longer is a start in progress
_POLL_SECONDS = 0.02


class AlreadyOpenError(RuntimeError):
    """Another FinHive process holds a slot. A fixed sentence: no path, no process id."""

    def __init__(self) -> None:
        super().__init__(ALREADY_OPEN)


def _open(path: Path) -> IO[bytes]:
    """Open (create) a lock file. A seam: the Windows tests track the handles it gives."""
    return open(path, "a+b")  # noqa: PTH123, SIM115 - the handle is what is locked


def _held(exc: OSError) -> bool:
    return exc.errno in file_lock.HELD_ERRNOS


def _slot_paths(folder: Path) -> list[Path]:
    return sorted(folder.glob("slot-*.lock"))


def _is_live(path: Path) -> bool:
    """True when another process holds `path`'s lock. A lockable slot is stale: it is unlocked
    again and deleted (a delete Windows refuses, say while a scanner has it open, is left for the
    next start; the file still blocks nothing). Any other lock failure is raised."""
    try:
        handle = _open(path)
    except FileNotFoundError:
        return False
    try:
        try:
            file_lock.try_lock(handle)
        except OSError as exc:
            if _held(exc):
                return True
            raise
        with contextlib.suppress(OSError):
            file_lock.unlock(handle)
    finally:
        handle.close()
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
    return False


@contextlib.contextmanager
def _gate(folder: Path, wait: float):
    deadline = time.monotonic() + wait
    with _open(folder / GATE_NAME) as handle:
        while True:
            try:
                file_lock.try_lock(handle)
                break
            except OSError as exc:
                if not _held(exc):
                    raise
                if time.monotonic() >= deadline:
                    raise AlreadyOpenError from None  # another FinHive is starting right now
                time.sleep(_POLL_SECONDS)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                file_lock.unlock(handle)


class InstanceSlot:
    """This process's slot: held until `release()` or the end of the process."""

    def __init__(self, folder: Path, path: Path, handle: IO[bytes]) -> None:
        self.folder = folder
        self.path = path
        self._handle: IO[bytes] | None = handle

    def others_alive(self) -> bool:
        """True when any OTHER slot in the folder is held by a live process (Q146's guard)."""
        return any(_is_live(p) for p in _slot_paths(self.folder) if p != self.path)

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        with contextlib.suppress(OSError):
            file_lock.unlock(handle)
        handle.close()
        with contextlib.suppress(OSError):
            self.path.unlink(missing_ok=True)


def claim(data_dir: Path, *, gate_wait: float = GATE_WAIT_SECONDS) -> InstanceSlot:
    """Claim this process's slot in `<data_dir>/.open/`. Raises `AlreadyOpenError` when another
    process holds one (or is claiming one for longer than `gate_wait`), and `OSError` for a lock
    or folder failure that is not "held" (a read-only data folder, a network drive with no lock
    support): the caller refuses to start either way."""
    folder = Path(data_dir) / SLOT_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    with _gate(folder, gate_wait):
        for path in _slot_paths(folder):
            if _is_live(path):
                raise AlreadyOpenError
        path = folder / f"slot-{os.getpid()}-{secrets.token_hex(4)}.lock"
        handle = _open(path)
        try:
            file_lock.try_lock(handle)  # nobody else can hold it: the gate is ours and it is new
        except BaseException:
            handle.close()
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            raise
    return InstanceSlot(folder, path, handle)


# ---- the one slot of this process ------------------------------------------------------------

_process_slot: InstanceSlot | None = None
_process_lock = threading.Lock()


def claim_for_process(data_dir: Path | None = None) -> InstanceSlot:
    """Claim the slot for this process once; a second call returns the same slot. `data_dir`
    defaults to the app's `DATA_DIR`, read when called (tests point it at tmp_path)."""
    global _process_slot
    with _process_lock:
        if _process_slot is None:
            if data_dir is None:
                from loan_manager import config

                data_dir = config.DATA_DIR
            _process_slot = claim(data_dir)
        return _process_slot


def process_slot() -> InstanceSlot | None:
    return _process_slot


def release_for_process() -> None:
    global _process_slot
    with _process_lock:
        slot, _process_slot = _process_slot, None
    if slot is not None:
        slot.release()
