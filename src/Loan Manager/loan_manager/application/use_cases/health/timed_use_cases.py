"""Which use-case methods the metrics timer wraps (lane I). `RunAgentTurn` is
left out: an agent turn is recorded with its own, richer metrics."""

from __future__ import annotations

from loan_manager.application.use_cases.data.export_loans import ExportLoans
from loan_manager.application.use_cases.data.import_loans import ImportLoans
from loan_manager.application.use_cases.loans.create_loan import CreateLoan
from loan_manager.application.use_cases.loans.delete_loan import DeleteLoan
from loan_manager.application.use_cases.loans.extend_loan import ExtendLoan
from loan_manager.application.use_cases.loans.get_autocomplete import GetAutocompleteValues
from loan_manager.application.use_cases.loans.get_loans import GetAllLoans
from loan_manager.application.use_cases.loans.mark_paidoff import MarkPaidOff
from loan_manager.application.use_cases.loans.recompute_statuses import RecomputeAllStatuses
from loan_manager.application.use_cases.loans.update_loan import UpdateLoan
from loan_manager.application.use_cases.reports.approve_report import ApproveReport
from loan_manager.application.use_cases.reports.calculate_interest import CalculateInterest
from loan_manager.application.use_cases.reports.decline_report import DeclineReport
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.application.use_cases.reports.get_recent_approved_reports import (
    GetRecentlyApprovedReports,
)
from loan_manager.application.use_cases.reports.get_reports import (
    GetPendingReports,
    UpdateReportRecord,
)
from loan_manager.application.use_cases.reports.undo_approved_report import UndoApprovedReport

TIMED_USE_CASES: tuple[tuple[type, str], ...] = (
    (ApproveReport, "execute"),
    (CalculateInterest, "execute"),
    (CreateLoan, "execute"),
    (DeclineReport, "execute"),
    (DeleteLoan, "execute"),
    (ExportLoans, "execute"),
    (ExtendLoan, "execute"),
    (GenerateReport, "execute"),
    (GetAllLoans, "execute"),
    (GetAutocompleteValues, "execute"),
    (GetPendingReports, "execute"),
    (GetRecentlyApprovedReports, "execute"),
    (ImportLoans, "preview"),
    (ImportLoans, "commit"),
    (MarkPaidOff, "execute"),
    (RecomputeAllStatuses, "execute"),
    (UndoApprovedReport, "execute"),
    (UpdateLoan, "execute"),
    (UpdateReportRecord, "execute"),
)
