"""`/api/approvals`: the approval queue (wave 2b, lane R2; wave 3, lane W-A; KCH-122, KCH-180).

`reports` is the one approval queue (decision Q2), so an approval's id is its report id. Every
signed-in role may read, a viewer included (Q19). Approve, reject and revert are the owner's
alone (Q19, ARD section 8 `reports_approve_owner_only`): a bookkeeper and a viewer get 403, and
no token gets 401.

The three actions go through the use cases the desktop uses (`ApproveReport`, `DeclineReport`,
`UndoApprovedReport`), so a form report and an agent proposal take the same path in every mode.
Each names the report's version in `If-Match` (Q43): the owner approves what he saw. The check
runs inside the use case's own transaction (`_expect`), so an action that is refused, or that
stops halfway, writes nothing (R3.8).
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Response

from loan_manager.api.concurrency import WRITE_ERRORS, IfMatchDep, etag_for
from loan_manager.api.deps import ContainerDep, CursorsDep, OwnerDep, PrincipalDep
from loan_manager.api.models.approvals import (
    APPROVAL_ACTION_ERRORS,
    APPROVAL_CONFLICTS,
    NOT_PENDING,
    SECURITIES_NOT_ACTIVE,
    ApprovalActionResult,
    ApprovalConflicts,
    ApprovalProblem,
    ApproveRequest,
    ApproveResult,
    SharedSecurity,
    refusal_response,
)
from loan_manager.api.models.common import Page
from loan_manager.api.models.reports import (
    NOT_FOUND,
    READ_ERRORS,
    ApiReportStatus,
    ApprovalResponse,
    ApprovalSummary,
    approval_response,
    approval_summary,
    to_api_status,
)
from loan_manager.api.routers.reports import ReportIdPath, fetch_report_page, role_lookup
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.use_cases.reports.approve_report import ApproveReport
from loan_manager.application.use_cases.reports.decline_report import DeclineReport
from loan_manager.application.use_cases.reports.read_reports import GetReportById
from loan_manager.application.use_cases.reports.undo_approved_report import (
    UndoApprovedReport,
)
from loan_manager.domain.value_objects.status import ReportStatus

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


@router.get("", response_model=Page[ApprovalSummary], responses=READ_ERRORS)
def list_approvals(
    container: ContainerDep,
    cursors: CursorsDep,
    principal: PrincipalDep,
    status: ApiReportStatus = ApiReportStatus.PENDING,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[ApprovalSummary]:
    rows, next_cursor = fetch_report_page(container, cursors, status, cursor, limit)
    return Page(items=[approval_summary(r) for r in rows], next_cursor=next_cursor)


_ETAG_HEADER = {
    200: {
        "description": "The approval",
        "headers": {
            "ETag": {
                "description": 'The report\'s version as `"v<n>"`: the `If-Match` of an '
                "approve, reject or revert",
                "schema": {"type": "string"},
            }
        },
    }
}


@router.get(
    "/{report_id}",
    response_model=ApprovalResponse,
    responses={**READ_ERRORS, **NOT_FOUND, **_ETAG_HEADER},
)
def read_approval(
    report_id: ReportIdPath,
    container: ContainerDep,
    principal: PrincipalDep,
    response: Response,
) -> ApprovalResponse:
    report = GetReportById(container.get_uow).execute(report_id)
    if report is None:
        raise HTTPException(status_code=404)
    response.headers["ETag"] = etag_for(report.row_version)  # the If-Match of an action
    return approval_response(report, role_lookup(container))


# ---- the owner's actions ---------------------------------------------------------------


class _Refused(Exception):
    """An action the report's own state forbids (not a stale version). Raised inside the
    transaction, answered as a 409 by the route."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _expect(
    report_id: str,
    version: int,
    *,
    pending: bool,
    decided_by: str,
    holders: dict[str, set[str]] | None = None,
) -> Callable[[Any], None]:
    """A check for the start of the use case's own transaction: the report exists (404), is at
    `version` (409 `edit_conflict`), and, when `pending`, is pending (409 `not_pending`).

    It then claims the row with a guarded write (`compare_and_swap`), so a writer that gets in
    after this read loses: two approvals of one report cannot both go on, and an edit that lands
    after the owner's read is refused, not approved over. The claim is part of the use case's
    transaction; if the action is refused or fails, it is rolled back with the rest.

    The claim also records who decided (`decided_by`, W-A N5, a user id): it is written in the
    same transaction as the action, so an action that is refused or fails leaves it as it was.

    `holders`, when given, is filled here with the OTHER pending reports that hold each of this
    report's reference ids (see `_pending_holders`), read in the same transaction as the claim."""

    def check(uow: Any) -> None:
        from loan_manager.infrastructure.database.models import ReportModel
        from loan_manager.infrastructure.database.versioning import compare_and_swap

        model = uow.session.query(ReportModel).filter(ReportModel.report_id == report_id).first()
        if model is None:
            raise HTTPException(status_code=404)
        if model.row_version != version:
            raise StaleVersionError(model.row_version)
        if pending and model.status != ReportStatus.PENDING.value:
            raise _Refused(NOT_PENDING)

        def claim() -> None:
            model.updated_at = datetime.now()
            model.decided_by = decided_by

        compare_and_swap(uow.session, model, version, claim)
        if holders is not None:
            holders.update(_pending_holders(uow.session, report_id))

    return check


class _Guarded:
    """A unit of work whose `__enter__` runs `check` first. A use case takes a factory of
    these, so the check sits in the use case's own transaction without editing the use case."""

    def __init__(self, inner: Any, check: Callable[[Any], None]) -> None:
        self._inner = inner
        self._check = check

    def __enter__(self) -> Any:
        uow = self._inner.__enter__()
        try:
            self._check(uow)
        except BaseException:
            self._inner.__exit__(*sys.exc_info())
            raise
        return uow

    def __exit__(self, *exc: Any) -> Any:
        return self._inner.__exit__(*exc)


def _guarded(container: Any, check: Callable[[Any], None]) -> Callable[[], _Guarded]:
    return lambda: _Guarded(container.get_uow(), check)


def _pending_holders(session: Any, report_id: str) -> dict[str, set[str]]:
    """For each reference id of this report's records, the OTHER pending reports that hold it.

    Two column reads of `report_records`, no row is loaded, so no name is decrypted. It runs
    inside the use case's transaction, after the claim, so the 409 names the reports the use
    case itself saw: a report decided a moment later does not change the answer."""
    from loan_manager.infrastructure.database.models import ReportModel, ReportRecordModel

    mine = {
        ref
        for (ref,) in session.query(ReportRecordModel.reference_id).filter(
            ReportRecordModel.report_id == report_id, ReportRecordModel.reference_id.isnot(None)
        )
    }
    holders: dict[str, set[str]] = {ref: set() for ref in mine}
    if not mine:
        return holders
    rows = (
        session.query(ReportRecordModel.reference_id, ReportRecordModel.report_id)
        .join(ReportModel, ReportRecordModel.report_id == ReportModel.report_id)
        .filter(
            ReportModel.status == ReportStatus.PENDING.value,
            ReportModel.report_id != report_id,
            ReportRecordModel.reference_id.in_(mine),
        )
    )
    for ref, other in rows:
        holders[ref].add(other)
    return holders


def _shared_securities(holders: dict[str, set[str]], ref_ids: list[str]) -> list[SharedSecurity]:
    """The conflict list: for each reference id, the OTHER pending reports that hold it."""
    return [
        SharedSecurity(reference_id=ref, report_ids=sorted(holders.get(ref, ())))
        for ref in sorted(set(ref_ids))
    ]


def _outcome(container: Any, report_id: str, response: Response) -> dict[str, Any]:
    """The report's status and version after the action; the version is also the `ETag`."""
    report = GetReportById(container.get_uow).execute(report_id)
    assert report is not None  # the action just ran on it and restarted its expiry clock
    response.headers["ETag"] = etag_for(report.row_version)
    return {
        "report_id": report_id,
        "status": to_api_status(report.status),
        "row_version": report.row_version,
    }


_CONFLICT = {
    409: {
        "model": ApprovalProblem,
        "description": "`edit_conflict`: the report changed since it was read "
        "(`current_version` says to what). Otherwise `code` says why it was refused, and "
        "`conflicts` lists the reference ids and report ids involved",
    },
}
_ACTION_RESPONSES: dict[int | str, dict[str, Any]] = {
    **APPROVAL_ACTION_ERRORS,
    **WRITE_ERRORS,
    **_CONFLICT,
}
_ETAG_ON_200 = {
    "description": 'The report\'s version after the action, as `"v<n>"`',
    "schema": {"type": "string"},
}


@router.post(
    "/{report_id}/approve",
    response_model=ApproveResult,
    responses={
        **_ACTION_RESPONSES,
        200: {"description": "Approved", "headers": {"ETag": _ETAG_ON_200}},
    },
)
def approve(
    principal: OwnerDep,
    report_id: ReportIdPath,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
    body: Annotated[ApproveRequest | None, Body()] = None,
) -> Any:
    """Approve a pending report: the securities change as the report says (R5.10). Another pending
    report that shares a security, or a security that was deleted, is a 409 with the conflicts; `force`
    approves anyway."""
    return approve_report_as(principal, report_id, version, container, response, body)


def approve_report_as(
    principal: Any,
    report_id: str,
    version: int,
    container: Any,
    response: Response,
    body: ApproveRequest | None = None,
    *,
    also_check: Callable[[Any], None] | None = None,
) -> Any:
    """The body of `approve`. `also_check`, when given, runs in the use case's own transaction
    right after the report is claimed, so a refusal rolls the claim back and changes nothing
    (Ask FinHive's confirm uses it to refuse an edit whose security moved on, Q197a). The approvals
    route itself never passes one."""
    force = body.force if body is not None else False
    holders: dict[str, set[str]] = {}
    claim = _expect(
        report_id, version, pending=True, decided_by=principal.user_id, holders=holders
    )

    def check(uow: Any) -> None:
        claim(uow)
        if also_check is not None:
            also_check(uow)

    use_case = ApproveReport(
        _guarded(container, check),
        container.recovery_service,
        container.backup_service,
        container.event_bus,
        clock=container.clock,
    )
    try:
        result = use_case.execute(report_id, force=force)
    except _Refused as refused:
        return refusal_response(refused.code)
    shared = (
        _shared_securities(holders, result.duplicate_ref_ids)
        if result.duplicate_ref_ids
        else []
    )
    conflicts = ApprovalConflicts(
        shared_with_pending=shared,
        deleted_reference_ids=result.deleted_ref_ids,
        inactive_reference_ids=result.inactive_ref_ids,
    )
    if result.inactive_ref_ids:  # a paid-off security is refused whatever `force` says
        return refusal_response(SECURITIES_NOT_ACTIVE, conflicts)
    if result.requires_confirmation:
        return refusal_response(APPROVAL_CONFLICTS, conflicts)
    if not result.success:  # not pending any more: the guard answers first, this is a backstop
        return refusal_response(NOT_PENDING)
    return ApproveResult(**_outcome(container, report_id, response), overridden=conflicts)


@router.post(
    "/{report_id}/reject",
    response_model=ApprovalActionResult,
    responses={
        **_ACTION_RESPONSES,
        200: {"description": "Rejected", "headers": {"ETag": _ETAG_ON_200}},
    },
)
def reject(
    principal: OwnerDep,
    report_id: ReportIdPath,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
) -> Any:
    """Reject a pending report: its status becomes `rejected` and the securities do not change
    (R5.11). The report keeps its rows for reading (Q49). The ledger keeps the word
    `Declined`; the API says `rejected` (Q3)."""
    use_case = DeclineReport(
        _guarded(
            container, _expect(report_id, version, pending=True, decided_by=principal.user_id)
        ),
        container.event_bus,
        clock=container.clock,  # the rejection starts the 7-day clock (Q121)
    )
    try:
        use_case.execute(report_id)
    except _Refused as refused:
        return refusal_response(refused.code)
    return ApprovalActionResult(**_outcome(container, report_id, response))


@router.post(
    "/{report_id}/revert",
    response_model=ApprovalActionResult,
    responses={
        **_ACTION_RESPONSES,
        200: {"description": "Reverted", "headers": {"ETag": _ETAG_ON_200}},
    },
)
def revert(
    principal: OwnerDep,
    report_id: ReportIdPath,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
) -> Any:
    """Revert an approved report: the securities go back as they were (R5.12). A report that cannot
    be undone (not approved, paid off, a kind that has no undo, or a security changed since) is a
    409 whose `code` is the reason."""
    use_case = UndoApprovedReport(
        _guarded(
            container, _expect(report_id, version, pending=False, decided_by=principal.user_id)
        ),
        container.event_bus,
        clock=container.clock,
    )
    result = use_case.execute(report_id)
    if not result.success:
        reason = result.reason or "not_approved"
        changed = (
            ApprovalConflicts(changed_reference_ids=result.conflict_ref_ids)
            if result.conflict_ref_ids
            else None
        )
        return refusal_response(reason, changed)
    return ApprovalActionResult(**_outcome(container, report_id, response))
