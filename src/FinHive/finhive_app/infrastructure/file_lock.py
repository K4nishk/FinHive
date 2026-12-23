"""Cross-process file locks, the primitives behind the ledger upgrade lock (#111), the backup
lock (lane SYNC) and lane W-ACCT's per-process slot file (Q160).

`try_lock(handle)` takes an exclusive lock on an open file without waiting; it raises `OSError`
while another process holds it, and `OSError.errno in HELD_ERRNOS` tells "held" from any other
failure. The operating system drops the lock when the handle closes or the process ends, so a
crash never leaves a stale one. Callers poll `try_lock` themselves, because each has its own
wait, deadline and busy error. One exclusive lock per file: `msvcrt.locking` has no shared mode.
"""

from __future__ import annotations

import errno
import sys

# What a failed non-blocking lock says when ANOTHER process holds it. Any other OSError (ENOLCK on
# a network folder with no lock daemon, EOPNOTSUPP, EBADF, ...) is not "busy": waiting does not
# help, so it is raised at once.
_held = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES}
if sys.platform == "win32":  # pragma: no cover - msvcrt.locking: EACCES, or EDEADLK after 10 tries
    _held.add(errno.EDEADLK)
HELD_ERRNOS: frozenset[int] = frozenset(_held)


def try_lock(handle) -> None:
    """Take the lock without waiting; raises OSError while another process holds it."""
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock(handle) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
