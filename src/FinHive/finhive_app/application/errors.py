"""Errors an application-layer caller raises and a presentation layer maps (wave 3, lane W0).

No SQLAlchemy type, no row data: an error here may reach an HTTP body or a log line.
"""

from __future__ import annotations


class StaleVersionError(Exception):
    """A write named a `row_version` that is no longer the stored one (KCH-121, Q43): someone
    else changed the row after the caller read it.

    It carries the CURRENT version and nothing else, never a row value, a name or an amount
    (rule 9), so the API can answer 409 with `current_version` and the client reload the row.
    The message is a fixed sentence for the same reason.
    """

    def __init__(self, current_version: int) -> None:
        super().__init__("That record was changed by someone else. Reload and try again.")
        self.current_version = current_version


class SecurityMovedError(StaleVersionError):
    """A security an Ask FinHive edit names was changed after the question was asked (C3 S1, N8).

    It is a `StaleVersionError` (the API answers 409 `edit_conflict`), but it names BOTH versions
    so they cannot be mixed up: `current_version` is the version of the REPORT the client sent in
    `If-Match` (it did not change: the claim is rolled back), and `security_version` is the security's own
    current version. Numbers only, never row data (rule 9)."""

    def __init__(self, report_version: int, security_version: int) -> None:
        super().__init__(report_version)
        self.security_version = security_version


class LedgerBusyError(Exception):
    """Another writer holds the ledger's write lock and did not let go in time (wave 3, W-I fix
    cycle, S5). Nothing was written; the caller may try again. Raised by
    `IUnitOfWork.lock_for_write`; the API answers 503 `ledger_busy` with `Retry-After`. It
    carries no data and a fixed sentence (rule 9), never the database's own message."""

    def __init__(self) -> None:
        super().__init__("The ledger is busy with another change. Try again in a moment.")
