"""Which use-case methods the metrics timer wraps (lane I). `RunAgentTurn` is
left out: an agent turn is recorded with its own, richer metrics."""

from __future__ import annotations

from finhive_app.application.use_cases.data.export_securities import ExportSecurities
from finhive_app.application.use_cases.data.import_securities import ImportSecurities
from finhive_app.application.use_cases.reports.approve_report import ApproveReport
from finhive_app.application.use_cases.reports.calculate_interest import CalculateInterest
from finhive_app.application.use_cases.reports.decline_report import DeclineReport
from finhive_app.application.use_cases.reports.generate_report import GenerateReport
from finhive_app.application.use_cases.reports.get_recent_approved_reports import (
    GetRecentlyApprovedReports,
)
from finhive_app.application.use_cases.reports.get_reports import (
    GetPendingReports,
    UpdateReportRecord,
)
from finhive_app.application.use_cases.reports.undo_approved_report import UndoApprovedReport
from finhive_app.application.use_cases.securities.create_security import CreateSecurity
from finhive_app.application.use_cases.securities.delete_security import DeleteSecurity
from finhive_app.application.use_cases.securities.extend_security import ExtendSecurity
from finhive_app.application.use_cases.securities.get_autocomplete import GetAutocompleteValues
from finhive_app.application.use_cases.securities.get_securities import GetAllSecurities
from finhive_app.application.use_cases.securities.mark_paidoff import MarkPaidOff
from finhive_app.application.use_cases.securities.recompute_statuses import RecomputeAllStatuses
from finhive_app.application.use_cases.securities.update_security import UpdateSecurity

TIMED_USE_CASES: tuple[tuple[type, str], ...] = (
    (ApproveReport, "execute"),
    (CalculateInterest, "execute"),
    (CreateSecurity, "execute"),
    (DeclineReport, "execute"),
    (DeleteSecurity, "execute"),
    (ExportSecurities, "execute"),
    (ExtendSecurity, "execute"),
    (GenerateReport, "execute"),
    (GetAllSecurities, "execute"),
    (GetAutocompleteValues, "execute"),
    (GetPendingReports, "execute"),
    (GetRecentlyApprovedReports, "execute"),
    (ImportSecurities, "preview"),
    (ImportSecurities, "commit"),
    (MarkPaidOff, "execute"),
    (RecomputeAllStatuses, "execute"),
    (UndoApprovedReport, "execute"),
    (UpdateSecurity, "execute"),
    (UpdateReportRecord, "execute"),
)
