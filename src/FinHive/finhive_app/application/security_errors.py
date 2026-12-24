"""Refusals the security write use cases raise and the API maps (wave 3, lane W-L).

Every class is a `ValueError`, so the desktop (which has always caught `ValueError` from
these use cases) keeps working. Each has a stable `code`. The messages are fixed sentences
that hold at most a reference id, never a name, a group or an amount (rule 9), and the API
never echoes them anyway: it answers with the code.
"""

from __future__ import annotations


class SecurityWriteRefused(ValueError):
    code = "refused"


class SecurityNotFound(SecurityWriteRefused):
    code = "not_found"

    def __init__(self, reference_id: str) -> None:
        super().__init__(f"Security not found: {reference_id}")


class SecurityNotActive(SecurityWriteRefused):
    """The security is archived (paid off): it cannot be edited, extended or paid off again."""

    code = "security_not_active"

    def __init__(self, reference_id: str) -> None:
        super().__init__(f"Security {reference_id} is not active")


class StatusChangeRefused(SecurityWriteRefused):
    """`Paidoff` is reached through a paid-off report only (R3.3), never an edit (R3.2)."""

    code = "status_change_refused"

    def __init__(self) -> None:
        super().__init__("A security is marked Paidoff through a paid-off report, not an edit")


class FutureDueDateRequired(SecurityWriteRefused):
    """`Active` on an overdue security needs a new due date in the future (R3.6)."""

    code = "future_due_date_required"

    def __init__(self) -> None:
        super().__init__("An overdue security needs a due date in the future to become Active")


class NewDueDateRequired(SecurityWriteRefused):
    code = "new_due_date_required"

    def __init__(self) -> None:
        super().__init__("new_due_date must be provided for securities with no due_date")


class NewDueDateNotAllowed(SecurityWriteRefused):
    code = "new_due_date_not_allowed"

    def __init__(self) -> None:
        super().__init__("new_due_date must be omitted for a security that has a due_date")


class NoDueDate(SecurityWriteRefused):
    code = "no_due_date"

    def __init__(self, reference_id: str) -> None:
        super().__init__(f"Cannot mark paidoff: security {reference_id} has no due_date")


class PaidoffAlreadyPending(SecurityWriteRefused):
    code = "paidoff_already_pending"

    def __init__(self, reference_id: str) -> None:
        super().__init__(f"A pending Paidoff report already exists for security {reference_id}")


class SecurityInPendingReport(SecurityWriteRefused):
    """The desktop's delete refuses a security a pending report names. The API does not (R4.3)."""

    code = "security_in_pending_report"

    def __init__(self, reference_id: str) -> None:
        super().__init__(f"Cannot delete security {reference_id}: it is part of a pending report")


class DepositInPendingReport(SecurityWriteRefused):
    """An extension moves the dates that a waiting report was worked out on, so the owner would
    approve figures for dates the deposit no longer has. Decide that report first."""

    code = "deposit_in_pending_report"

    def __init__(self, reference_id: str) -> None:
        super().__init__(f"Cannot extend deposit {reference_id}: it is part of a pending report")


class DueDateMismatch(SecurityWriteRefused):
    """A due period and a due date that do not agree (R1.2: due date = giving date + period)."""

    code = "due_date_mismatch"

    def __init__(self) -> None:
        super().__init__("The due date is not the giving date plus the due period")


class DateOutOfRange(SecurityWriteRefused):
    """A new date would leave the calendar (a security near year 9999 and a long period)."""

    code = "date_out_of_range"

    def __init__(self) -> None:
        super().__init__("That period takes the date out of the calendar")


class NoDueDateToExtend(SecurityWriteRefused):
    """A bulk extend moves every security's own due date, so each needs one. (A single extend of an
    undated security names its new due date.) Nothing is dropped silently: the whole request fails."""

    code = "no_due_date"

    def __init__(self, reference_id: str) -> None:
        super().__init__(f"Security {reference_id} has no due_date to extend from")
