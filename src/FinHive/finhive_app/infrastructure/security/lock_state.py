"""Who locked FinHive, and what opens it again (Q243, Q245).

A lock forgets the master key. What it takes to open again:

- **idle**, the first and the second in a row, and **manual** (the Lock button): the key drive
  unplugged and plugged in again opens FinHive with no password. A drive that stayed in proves
  nothing about who is at the PC, so FinHive then ends every session and asks for a sign-in.
- **idle**, the third in a row, and **lockdown**: always a sign-in.

`lock.json` beside the rotation record keeps this over a restart, so that closing FinHive and
starting it again is not a way around the sign-in. It holds one word and one number: no secret.
Somebody who can change the file can read the key drive too, so it is not signed.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

FILE_NAME = "lock.json"
IDLE, MANUAL, LOCKDOWN = "idle", "manual", "lockdown"
REASONS = (IDLE, MANUAL, LOCKDOWN)
SIGN_IN_AT = 3  # the third idle lock in a row


class LockState:
    def __init__(self, folder: Path) -> None:
        self._file = Path(folder) / FILE_NAME
        self.reason: str | None = None
        self.idle_locks = 0
        self.drive_was_out = False
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
            reason, count = raw["reason"], raw["idle_locks"]
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError):
            self.reason = LOCKDOWN  # unreadable: the careful answer is to ask for a sign-in
            return
        self.reason = reason if reason in (*REASONS, None) else LOCKDOWN
        self.idle_locks = count if isinstance(count, int) and count >= 0 else SIGN_IN_AT

    def _save(self) -> None:
        """A record that cannot be written never stops a lock; the lock itself is in memory."""
        temp = self._file.with_name(f".{FILE_NAME}.tmp")
        try:
            if self.reason is None and self.idle_locks == 0:
                self._file.unlink(missing_ok=True)
                return
            self._file.parent.mkdir(parents=True, exist_ok=True)
            body = {"reason": self.reason, "idle_locks": self.idle_locks}
            temp.write_text(json.dumps(body), encoding="utf-8")
            os.replace(temp, self._file)
        except OSError as exc:
            logger.error("the lock record could not be written (%s)", type(exc).__name__)

    @property
    def always_signs_in(self) -> bool:
        """Whatever happens to the drive."""
        return self.reason == LOCKDOWN or (
            self.reason == IDLE and self.idle_locks >= SIGN_IN_AT
        )

    @property
    def needs_sign_in(self) -> bool:
        if self.reason is None:
            return False  # FinHive was not locked: a normal start
        return self.always_signs_in or not self.drive_was_out

    def locked(self, reason: str) -> None:
        self.reason = reason
        self.drive_was_out = False
        if reason == IDLE:
            self.idle_locks += 1
        self._save()

    def opened(self) -> None:
        self.reason = None
        self.drive_was_out = False
        self._save()

    def signed_in(self) -> None:
        """A password was typed: the count of idle locks in a row starts again."""
        if self.idle_locks:
            self.idle_locks = 0
            self._save()
