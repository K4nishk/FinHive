"""extend_security / extend_overdue_batch: PROPOSE extending a security's due date,
singly or for a whole overdue group in one report (KCH-243).

Both tools only ever write a MONTHLY report via `propose_common.submit` --
neither touches a security directly (ARB D-6: no security writes from the agent
boundary; the AST guard in `test_agent_import_guard.py` enforces this
statically by denying `extend_security` (the mutating use case) and every other
security-writing import from this package).

`ExtendSecurityTool` follows the same undated-extend convention
`use_cases/securities/extend_security.py` already uses for the FORM path: a security
with no due_date needs an explicit `new_due_date` (post_giving=today,
post_due=new_due_date); a security that already has one extends by `months`
from its existing due_date, and `new_due_date` must be omitted there.

`ExtendOverdueBatchTool` reuses `CalculateInterest` (Ponytail rung 2) over
every ACTIVE security in the resolved group, then keeps only the ones
`StatusEngine.compute(...)` -- never the persisted `securities.status` column,
CLAUDE.md -- says are OVERDUE at `clock.today()`. An overdue security with no
due_date cannot be extended by a batch (there is nowhere to ask the model
for N different `new_due_date`s), so it is EXCLUDED and counted in
`skipped_undated`, never silently applied. A security already named by another
PENDING report is excluded too (`skipped_pending`) -- proposing a second
change over an unapproved first one is confusing, not incremental. Zero
remaining securities is NOTHING_TO_PROPOSE, and no report is generated at all.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from dateutil.relativedelta import relativedelta

from finhive_app.application.agent.tools.observations import ErrorCode, error, ok
from finhive_app.application.agent.tools.propose_common import (
    LIST_ARGUMENT,
    ProposalContext,
    line_to_record,
    named_list,
    other_list_error,
    pending_ref_ids,
    resolve_group,
    submit,
    which_list_error,
)
from finhive_app.application.dtos.calculation_dto import CalculationRequestDTO
from finhive_app.application.dtos.report_dto import ReportRecordDTO
from finhive_app.application.dtos.security_dto import SecurityFilterDTO
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.security_dates import check_within_range
from finhive_app.application.use_cases.reports.calculate_interest import (
    CalculateInterest,
)
from finhive_app.application.use_cases.reports.generate_report import GenerateReport
from finhive_app.application.use_cases.reports.get_reports import GetPendingReports
from finhive_app.application.use_cases.securities.build_entity_resolver import (
    BuildEntityResolver,
)
from finhive_app.application.use_cases.securities.get_autocomplete import (
    GetAutocompleteValues,
)
from finhive_app.application.use_cases.securities.get_securities import GetAllSecurities
from finhive_app.domain.services.report_figures import work_out
from finhive_app.domain.services.status_engine import StatusEngine
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportList,
    SecurityStatus,
)

_NEXT_ACTION_PENDING = (
    "a report is now awaiting approval in Pending Approval; do NOT say the "
    "extension is done -- tell the user it is proposed and needs their approval"
)


class ExtendSecurityTool:
    def __init__(
        self,
        get_all_securities: GetAllSecurities,
        get_pending_reports: GetPendingReports,
        generate_report: GenerateReport,
        clock: Clock,
        ctx: ProposalContext,
        get_all_deposits: GetAllSecurities | None = None,
    ) -> None:
        self._get_all_securities = get_all_securities
        self._get_all_deposits = get_all_deposits
        self._get_pending_reports = get_pending_reports
        self._generate_report = generate_report
        self._clock = clock
        self._ctx = ctx

    def execute(self, args: Any) -> dict[str, Any]:
        readers = {ReportList.SECURITIES: self._get_all_securities}
        if self._get_all_deposits is not None:
            readers[ReportList.DEPOSITS] = self._get_all_deposits
        chosen = args.list
        found = {}
        for name, reader in readers.items():
            row = next((r for r in reader.execute() if r.reference_id == args.ref_id), None)
            if row is not None:
                found[name] = row
        if len(found) > 1:  # found in both lists: only the user's own word decides
            asked = self._ctx.list_asked_for(chosen)
            if asked is None:
                return which_list_error()
            found = {asked: found[asked]}
        list_name, security = next(iter(found.items()), (ReportList.SECURITIES, None))
        if security is None:
            return error(
                ErrorCode.REF_ID_NOT_FOUND,
                f"no active security found for reference_id {args.ref_id!r}",
                "confirm the reference_id with the user, or use query_securities/"
                "resolve_entity to find the correct one",
                ref_id=args.ref_id,
            )

        if args.ref_id in pending_ref_ids(self._get_pending_reports, list_name):
            return error(
                ErrorCode.ALREADY_PENDING,
                "a pending report already proposes a change to this security",
                "tell the user this security already has a proposal awaiting "
                "approval; do not propose a second one until it is resolved",
                ref_id=args.ref_id,
            )

        today = self._clock.today()

        if security.due_date is None:
            if args.new_due_date is None:
                return error(
                    ErrorCode.UNDATED_SECURITY,
                    "this security has no due date to extend from",
                    "call extend_security again with new_due_date set to the "
                    "agreed new due date (ISO YYYY-MM-DD, after today)",
                    ref_id=args.ref_id,
                )
            if args.new_due_date <= today:
                return error(
                    ErrorCode.NEW_DUE_DATE_INVALID,
                    "new_due_date must be strictly after today",
                    "ask the user for a new_due_date that is after today, "
                    "then retry",
                    ref_id=args.ref_id,
                )
            post_giving = today
            post_due = args.new_due_date
        else:
            if args.new_due_date is not None:
                return error(
                    ErrorCode.NEW_DUE_DATE_INVALID,
                    "this security already has a due date; new_due_date must be omitted",
                    "call extend_security again without new_due_date -- it "
                    "extends from the security's existing due date by months",
                    ref_id=args.ref_id,
                )
            post_giving = security.due_date
            post_due = post_giving + relativedelta(months=args.months)

        if list_name is ReportList.DEPOSITS:
            check_within_range(post_due)
        figures = work_out(
            list_name,
            int(security.amount),
            args.rate,
            Decimal("0"),
            args.months,
            ExtensionPeriodUnit.MONTHS,
            args.tds_flag,
        )
        record = ReportRecordDTO(
            id=None,
            report_id="",
            reference_id=security.reference_id,
            borrower_name=security.borrower_name,
            depositor_name=security.depositor_name,
            depositor_group=security.depositor_group,
            amount=security.amount,
            giving_date=security.giving_date,
            due_date=security.due_date,
            extension_period=args.months,
            extension_period_unit=ExtensionPeriodUnit.MONTHS,
            interest_rate=args.rate,
            commission_rate=Decimal("0"),
            tds_flag=args.tds_flag,
            interest_amount=figures.interest,
            commission_amount=figures.commission,
            tds_amount=figures.tds,
            chq_amount=figures.chq,
            post_extension_giving_date=post_giving,
            post_extension_due_date=post_due,
            paidoff_date=None,
            borrower_group=security.borrower_group,
            due_period=security.due_period,
        )

        report = submit(
            self._generate_report, CalculationMode.MONTHLY, [record], self._ctx, list_name
        )

        return ok(
            **named_list(list_name),
            report_id=str(report.report_id),
            mode=report.report_mode.value,
            item_count=1,
            items=[
                {
                    "ref_id": args.ref_id,
                    "new_due_date": post_due.isoformat(),
                    "interest": figures.interest,
                }
            ],
            months=args.months,
            rate_percent=args.rate,
            total_amount=int(security.amount),
            total_interest=figures.interest,
            next_action=_NEXT_ACTION_PENDING,
        )


class ExtendOverdueBatchTool:
    def __init__(
        self,
        get_all_securities: GetAllSecurities,
        get_autocomplete: GetAutocompleteValues,
        build_resolver: BuildEntityResolver,
        get_pending_reports: GetPendingReports,
        calculate_interest: CalculateInterest,
        generate_report: GenerateReport,
        clock: Clock,
        ctx: ProposalContext,
        deposits: tuple[GetAllSecurities, GetAutocompleteValues, BuildEntityResolver]
        | None = None,
    ) -> None:
        self._deposits = deposits
        self._get_all_securities = get_all_securities
        self._get_autocomplete = get_autocomplete
        self._build_resolver = build_resolver
        self._get_pending_reports = get_pending_reports
        self._calculate_interest = calculate_interest
        self._generate_report = generate_report
        self._clock = clock
        self._ctx = ctx

    def execute(self, args: Any) -> dict[str, Any]:
        lists = {
            ReportList.SECURITIES: (
                self._get_all_securities,
                self._get_autocomplete,
                self._build_resolver,
            )
        }
        if self._deposits is not None:
            lists[ReportList.DEPOSITS] = self._deposits
        chosen = args.list
        resolved, errors = {}, {}
        for name, (_, autocomplete, build_resolver) in lists.items():
            value, err = resolve_group(
                args.borrower_group, "borrower_group", autocomplete, build_resolver.execute()
            )
            if err is None:
                resolved[name] = value
            else:
                errors[name] = err
        if not resolved:
            return next(iter(errors.values()))
        # The user's own word decides, also when only the other list has the group (Q225).
        asked = self._ctx.list_asked_for(chosen, args.borrower_group, *resolved.values())
        if asked is None:
            only = next(iter(resolved))
            if len(resolved) > 1 or chosen not in (None, LIST_ARGUMENT[only]):
                return which_list_error()
            asked = only
        elif asked not in resolved:
            return other_list_error(asked)
        list_name, group = asked, resolved[asked]
        get_all = lists[list_name][0]

        today = self._clock.today()
        calc_result = self._calculate_interest.execute(
            CalculationRequestDTO(
                mode=CalculationMode.MONTHLY,
                list_name=list_name,
                filters=SecurityFilterDTO(borrower_group=group),
                interest_rate=args.rate,
                commission_rate=Decimal("0"),
                extension_period=args.months,
                extension_period_unit=ExtensionPeriodUnit.MONTHS,
                tds_flag=False,
            )
        )

        overdue_lines = [
            line
            for line in calc_result.lines
            if StatusEngine.compute(line.giving_date, line.due_date, today)
            == SecurityStatus.OVERDUE
        ]
        skipped_undated = sorted(
            line.reference_id for line in overdue_lines if line.due_date is None
        )
        dated_overdue = [line for line in overdue_lines if line.due_date is not None]

        already_pending = pending_ref_ids(self._get_pending_reports, list_name)
        skipped_pending = sorted(
            line.reference_id for line in dated_overdue if line.reference_id in already_pending
        )
        eligible = [
            line for line in dated_overdue if line.reference_id not in already_pending
        ]

        if not eligible:
            return error(
                ErrorCode.NOTHING_TO_PROPOSE,
                "no overdue security in this group is eligible to extend",
                "tell the user no proposal was created, and why: how many "
                "overdue securities have no due date and how many already have a "
                "pending proposal",
                skipped_undated=skipped_undated,
                skipped_pending=skipped_pending,
            )

        # depositor_group/borrower_group/due_period aren't on
        # CalculationLineDTO (see line_to_record's docstring) -- one extra
        # GetAllSecurities call over the same group fills them in.
        by_ref = {
            security.reference_id: security
            for security in get_all.execute(
                SecurityFilterDTO(borrower_group=group)
            )
        }

        records = []
        items = []
        for line in eligible:
            security = by_ref.get(line.reference_id)
            record = line_to_record(
                line,
                depositor_group=security.depositor_group if security else None,
                borrower_group=security.borrower_group if security else group,
                due_period=security.due_period if security else None,
            )
            if list_name is ReportList.DEPOSITS:
                # A deposits calculation moves no date (Q211); an extension does.
                new_due = line.due_date + relativedelta(months=args.months)
                check_within_range(new_due)
                record = record.model_copy(
                    update={
                        "post_extension_giving_date": line.due_date,
                        "post_extension_due_date": new_due,
                    }
                )
            records.append(record)
            items.append(
                {
                    "ref_id": line.reference_id,
                    "new_due_date": record.post_extension_due_date.isoformat(),
                    "interest": line.interest_amount,
                }
            )

        report = submit(
            self._generate_report, CalculationMode.MONTHLY, records, self._ctx, list_name
        )

        total_amount = sum(line.amount for line in eligible)
        total_interest = sum((line.interest_amount for line in eligible), Decimal("0"))

        return ok(
            **named_list(list_name),
            report_id=str(report.report_id),
            mode=report.report_mode.value,
            item_count=len(records),
            items=items,
            months=args.months,
            rate_percent=args.rate,
            total_amount=total_amount,
            total_interest=total_interest,
            skipped_undated=skipped_undated,
            skipped_pending=skipped_pending,
            next_action=(
                f"a report covering {len(records)} entries is now awaiting "
                "approval in Pending Approval; do NOT say it is done -- tell "
                "the user how many of the group's overdue securities were "
                "proposed and, if any were skipped, why (no due date, or "
                "already pending)"
            ),
        )
