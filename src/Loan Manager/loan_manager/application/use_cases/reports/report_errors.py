"""Errors the report write use cases raise (wave 3, lane W-C).

A fixed message each: no name, group, amount or reference id ever goes in one (rule 9).
`RecordNotFoundError` and `UnknownLoansError` are `ValueError`s, as the desktop already
catches `ValueError` from these use cases.
"""

from __future__ import annotations


class RecordNotFoundError(ValueError):
    """No such report record, or it belongs to another report."""

    def __init__(self) -> None:
        super().__init__("Report record not found.")


class ReportNotPendingError(Exception):
    """Only a pending report can change; this one was decided already (or is gone)."""

    def __init__(self) -> None:
        super().__init__("Only a pending report can be changed.")


class UnknownLoansError(ValueError):
    """A report named a loan that does not exist or is no longer active."""

    def __init__(self) -> None:
        super().__init__("A loan in the request does not exist or is not active.")


class ReportNotFoundError(ValueError):
    """No report with that id."""

    def __init__(self) -> None:
        super().__init__("Report not found.")


class ReportNotModifiableError(Exception):
    """Only a Monthly, Daily, Both or Paid-off report can be modified (Q65)."""

    def __init__(self) -> None:
        super().__init__("This kind of report cannot be modified.")
