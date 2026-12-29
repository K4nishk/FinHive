from enum import Enum


class SecurityStatus(str, Enum):
    ACTIVE = "Active"
    OVERDUE = "Overdue"
    PENDING = "Pending"
    PAIDOFF = "Paidoff"

class ReportStatus(str, Enum):
    PENDING = "Pending"
    APPROVED = "Approved"
    DECLINED = "Declined"
    # KCH-244: an APPROVED report undone by UndoApprovedReport. reports.status
    # is String(10) with no CHECK constraint -- "Reverted" (8 chars) fits, so
    # no migration is needed.
    REVERTED = "Reverted"

class CalculationMode(str, Enum):
    MONTHLY = "Monthly"
    DAILY = "Daily"
    BOTH = "Both"
    PAIDOFF = "Paidoff"
    CREATE = "Create"
    # KCH-243: an agent update_security proposal -- borrower_name/depositor_name/
    # amount only, never dates/status/groups. approve_report.py has a
    # dedicated branch; UndoApprovedReport (KCH-244) refuses to undo one
    # (unrecognized_report_mode) rather than silently no-opping.
    UPDATE = "Update"
    # Wave 3 (W-L, Q33): a bulk delete waiting for the owner. One row per security to remove
    # (name, amount and dates as snapshot); approve_report.py deletes them, and
    # UndoApprovedReport refuses it (unrecognized_report_mode): a deleted row is not restored.
    DELETE = "Delete"
    # Wave 3 (W-I, R6.4): an import row that replaces a security waits for the owner. One row per
    # security: the PROPOSED names, groups, amount and dates (the security is only changed on
    # approval). approve_report.py has a branch; UndoApprovedReport refuses it (the replaced values
    # are not
    # kept). The value is 7 characters: `reports.report_mode` is String(10).
    REPLACE = "Replace"

class ReportList(str, Enum):
    """Which list a report is about (`reports.list_name`, Alembic 0019). A report holds rows of one
    list only, and the list decides the sums (`report_figures`) and what an approval changes."""

    SECURITIES = "securities"
    DEPOSITS = "deposits"

class ExtensionPeriodUnit(str, Enum):
    MONTHS = "months"
    DAYS = "days"

class ReportActor(str, Enum):
    """Who proposed a report (KCH-242): a human via the form, or the agent
    (`Ask FinHive`, KCH-243+) on the user's behalf. Stored in `reports.actor`
    as a 5-char code (`String(5)`), so both members' values must fit."""
    FORM = "FORM"
    AGENT = "AGENT"
