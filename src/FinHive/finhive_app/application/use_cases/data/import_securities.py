from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from finhive_app.application.dtos.import_dto import ImportPreviewDTO, ImportResultDTO
from finhive_app.application.dtos.report_dto import GenerateReportDTO, ReportRecordDTO
from finhive_app.application.errors import LedgerBusyError
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock, SystemClock
from finhive_app.application.interfaces.spreadsheet import (
    MAX_MINT_ATTEMPTS,
    DuplicateReferenceIdError,
    ImportMessage,
    ImportMessageCode,
    ParsedFile,
    ParsedRow,
    SpreadsheetReader,
    SpreadsheetSource,
)
from finhive_app.application.security_dates import LAST_DATE
from finhive_app.application.use_cases.reports.generate_report import GenerateReport
from finhive_app.application.write_lock import lock_for_write
from finhive_app.domain.entities.security import Security
from finhive_app.domain.errors import LedgerChangedSincePreviewError
from finhive_app.domain.repositories.security_repository import SecurityNotFoundError
from finhive_app.domain.services.reference_id_service import (
    DepositReferenceIdService,
    ReferenceIdService,
)
from finhive_app.domain.services.status_engine import StatusEngine
from finhive_app.domain.value_objects.money import Money
from finhive_app.domain.value_objects.reference_id import ReferenceId
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportList,
)


@dataclass
class _Plan:
    """One file row, checked against the rest of the file before any write."""
    row: ParsedRow
    reference_id: str | None  # an explicit, well-formed id; None -> one is minted
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    problem_items: list[ImportMessage] = field(default_factory=list)
    note_items: list[ImportMessage] = field(default_factory=list)

    def message(self) -> str:
        return f"Line {self.row.line}: {'; '.join(self.problems)}"

    def add_problem(self, code: ImportMessageCode, text: str, field_name: str | None,
                    first: bool = False) -> None:
        item = ImportMessage(code, f"Line {self.row.line}: {text}", self.row.line, field_name)
        if first:
            self.problems.insert(0, text)
            self.problem_items.insert(0, item)
        else:
            self.problems.append(text)
            self.problem_items.append(item)

    def add_note(self, code: ImportMessageCode, text: str, field_name: str | None) -> None:
        self.notes.append(text)
        self.note_items.append(
            ImportMessage(code, f"Line {self.row.line}: {text}", self.row.line, field_name)
        )


@dataclass(frozen=True)
class ImportRules:
    """Rules the HTTP API adds to an import. With none (the defaults) an import behaves as it
    first did (it may bring a deleted id back, replace an archived security, and applies a replacement
    at once). Each rule refuses a ROW (never the file), with a code and no cell text:

    - `refuse_retired_ids` (Q51, R4.1): a row that names an id no security holds, in a month whose
      counter has reached it, names a deleted security's id (a delete holds its id in the counter,
      W-L): the id is not issued again.
    - `refuse_archived` (Q50): a row that would replace an archived (paid-off) security.
    - `bound_values`: a value no security could hold (the bounds of the security write routes).
    - `queue_replacements` (R6.4): a row that replaces a security is not applied. The owner decides:
      all of one import's replacements wait in ONE `REPLACE` report. New rows are applied.
    """

    refuse_retired_ids: bool = False
    refuse_archived: bool = False
    bound_values: bool = False
    queue_replacements: bool = False


API_IMPORT_RULES = ImportRules(
    refuse_retired_ids=True,
    refuse_archived=True,
    bound_values=True,
    queue_replacements=True,
)
DEPOSIT_IMPORT_RULES = API_IMPORT_RULES  # Q224: a deposit is replaced as a security is

MAX_TEXT_LENGTH = 200
CONTROL_CHARACTER = re.compile(r"[\x00-\x1f]")  # C0: TAB, LF and CR too, in a one-line name
MAX_AMOUNT = 10**12
MAX_ORDER = 999_999_999
MAX_REFERENCE_LENGTH = 40  # Python refuses to read a number of over 4,300 digits
FIRST_DATE = date(1900, 1, 1)


class ImportSecurities:
    """Preview and commit share one check (`_plan`), so the preview's
    "ready / will be skipped" counts are exactly what commit does. Under any rules, a row whose
    id has the other list's shape is refused (Q209): it came from the other list's file."""

    def __init__(
        self,
        uow_factory: Callable,
        reader: SpreadsheetReader,
        clock: Clock | None = None,
        rules: ImportRules | None = None,
        event_bus: EventBus | None = None,
        ids: type[ReferenceIdService] = ReferenceIdService,
    ) -> None:
        """`ids` is the numbering of the list `uow_factory` opens (securities, or deposits)."""
        self._uow_factory = uow_factory
        self._reader = reader
        self._ref_id_service = ids()
        self._list_name = (
            ReportList.DEPOSITS if ids is DepositReferenceIdService else ReportList.SECURITIES
        )
        self._other_ids = (
            DepositReferenceIdService if ids is ReferenceIdService else ReferenceIdService
        )
        self._clock = clock or SystemClock()
        self._rules = rules or ImportRules()
        if self._rules.queue_replacements and event_bus is None:
            raise ValueError("an import that queues replacements needs an event bus")
        self._reports = GenerateReport(uow_factory, event_bus, self._clock) if event_bus else None

    def preview(self, source: SpreadsheetSource) -> ImportPreviewDTO:
        parsed = self._reader.read(source)
        if parsed.file_error:
            return ImportPreviewDTO(
                total_new=0, total_overwrite=0, sample_overwrite_ids=[],
                file_path=source.file_name, file_error=parsed.file_error,
                error_items=_file_error_items(parsed),
            )

        plans = self._plan(parsed)
        new_count = overwrite_count = 0
        overwrite_ids: list[str] = []
        approved: dict[str, int] = {}
        with self._uow_factory() as uow:
            existing = self._read_ledger(uow, plans)
            self._apply_rules(uow, plans, existing)
            warnings = self._duplicates(uow, plans) + self._already_waiting(uow, plans, existing)
        for plan in plans:
            if plan.problems:
                continue
            found = existing.get(plan.reference_id) if plan.reference_id else None
            if found:
                overwrite_count += 1
                approved[plan.reference_id] = found.id
                if len(overwrite_ids) < 10:
                    overwrite_ids.append(plan.reference_id)
            else:
                new_count += 1

        invalid = [plan for plan in plans if plan.problems]
        return ImportPreviewDTO(
            total_new=new_count,
            total_overwrite=overwrite_count,
            sample_overwrite_ids=overwrite_ids,
            overwrite_ids=approved,
            file_path=source.file_name,
            total_invalid=len(invalid),
            problems=[plan.message() for plan in invalid],
            notes=parsed.warnings + _summarise_notes(plans),
            column_map=parsed.column_map,
            ignored_columns=parsed.ignored_columns,
            problem_items=[item for plan in invalid for item in plan.problem_items],
            note_items=list(parsed.warning_items) + _summarise_note_items(plans),
            warning_items=sorted(warnings, key=lambda item: item.line),
        )

    def commit(
        self,
        source: SpreadsheetSource,
        overwrite_existing: bool = True,
        approved_overwrites: Mapping[str, int] | None = None,
    ) -> ImportResultDTO:
        """Insert or overwrite every row that passed the checks; skip the rest
        with their reasons. A storage failure rolls back the whole import.

        `approved_overwrites` is what the owner was shown: `{reference_id:
        database id}` for each row the preview called an overwrite (the
        preview's `overwrite_ids`). Only those securities are replaced, and only
        while they are still the securities the owner saw. A row shown as new
        is only ever inserted. If the ledger no longer matches (a new row's
        id now exists, an approved security is gone or is another security), nothing
        is written. None means nothing was approved. With
        `overwrite_existing=False` a row whose id exists is skipped.

        With `ImportRules.queue_replacements` (the API) an approved replacement is not applied:
        the rows wait in one REPLACE report, written in the same transaction as the new rows.
        The write lock is taken first, so a create or a delete cannot slip in between the reads
        and the writes (a deleted id is never minted again, two securities never share an id).

        (#83: the overwrite used to follow whatever the book held at commit
        time, so a security another writer created during the preview was
        replaced.)"""
        approved = dict(approved_overwrites or {}) if overwrite_existing else {}
        parsed = self._reader.read(source)
        if parsed.file_error:
            return ImportResultDTO(
                inserted=0, updated=0, skipped=0, errors=[parsed.file_error],
                error_items=_file_error_items(parsed),
            )

        plans = self._plan(parsed)
        today = self._clock.today()
        now = datetime.now()
        inserted = updated = skipped = 0
        queued: list[_Plan] = []
        report_id: str | None = None
        report = None

        with self._uow_factory() as uow:
            try:
                lock_for_write(uow)
            except LedgerBusyError:
                return self._ledger_busy(len(plans))
            # Every read the rules need happens now, before this import writes anything, so a
            # row is judged on the book as it was: the same verdict the preview gave.
            ledger = self._read_ledger(uow, plans)
            self._apply_rules(uow, plans, ledger)
            errors = [plan.message() for plan in plans if plan.problems]
            error_items = [item for plan in plans if plan.problems for item in plan.problem_items]
            skipped += len(errors)

            # Rows carrying their own reference_id go first, so an id minted for
            # a row without one can never land on an id a later row names.
            ready = sorted(
                (p for p in plans if not p.problems), key=lambda p: p.reference_id is None
            )
            for plan in ready:
                existing = ledger.get(plan.reference_id) if plan.reference_id else None
                if existing and not overwrite_existing:
                    skipped += 1
                    continue
                if plan.reference_id and not self._matches_approval(
                    plan.reference_id, existing, approved
                ):
                    return self._ledger_changed(uow, plan, len(plans))
                if existing and self._rules.queue_replacements:
                    queued.append(plan)
                    continue
                if plan.reference_id:
                    self._advance_counter(uow, plan.reference_id)

                try:
                    self._save(uow, plan, existing, today, now, approved)
                except (SecurityNotFoundError, DuplicateReferenceIdError) as exc:
                    if plan.reference_id is None:  # a minted row that ran out of tries
                        return self._save_failed(uow, plan, len(plans), exc)
                    # Another writer got there between the read and the write.
                    return self._ledger_changed(uow, plan, len(plans))
                except Exception as exc:  # noqa: BLE001 -- reported, then the whole import is undone
                    return self._save_failed(uow, plan, len(plans), exc)
                if existing:
                    updated += 1
                else:
                    inserted += 1
            if queued:
                try:
                    report = self._reports.stage(
                        uow, self._replace_report(queued, ledger, today, self._list_name)
                    )
                except Exception as exc:  # noqa: BLE001 -- reported, then the whole import is undone
                    return self._report_failed(uow, len(plans), exc)
                report_id = report.report_id
            uow.commit()

        if report is not None:
            self._reports.announce(report)
        return ImportResultDTO(
            inserted=inserted, updated=updated, skipped=skipped,
            errors=errors, error_items=error_items,
            queued=len(queued), report_id=report_id,
        )

    # --- the preview's warnings -----------------------------------------------

    def _duplicates(self, uow, plans: list[_Plan]) -> list[ImportMessage]:
        """The rows that get a new id although the same borrower, depositor, amount, giving date
        and due date are already in this list (paid-off entries too) or on another line.
        A row whose giving date is blank is compared on the other four only: it is stored with the
        day of its import, so the same file on a later day would match nothing.

        As `GetMatches` does: names are compared by blind index, and only the amounts of rows
        that agree on all but the amount are decrypted. No message holds a value of the row."""
        ready = [plan for plan in plans if not plan.problems]
        if all(plan.reference_id for plan in ready):
            return []
        today = self._clock.today()
        keys: dict[int, list[tuple]] = {}
        line_of: dict[tuple, int] = {}  # the first line that holds these values
        first_line: dict[int, int] = {}  # each line, to the line it is a copy of (or itself)
        dated_line: dict[tuple, int] = {}  # the same without the date, for a row with none
        for plan in sorted(ready, key=lambda p: p.reference_id is None):  # rows with an id first
            values = plan.row.values
            keys[plan.row.line] = uow.securities.candidate_match_keys(
                values["borrower_name"],
                values["depositor_name"] or "",
                values["giving_date"] or today,  # as `_security` stores it
                values["due_date"],
            )
            key = keys[plan.row.line][0]
            first_line[plan.row.line] = line_of.setdefault((key, values["amount"]), plan.row.line)
            if values["giving_date"] is None:
                keys[plan.row.line] = [_any_date(k) for k in keys[plan.row.line]]
            elif values["giving_date"] != today:  # `line_of` pairs today's date with a blank one
                dated_line.setdefault((_any_date(key), values["amount"]), plan.row.line)

        wanted = {k for p in ready if p.reference_id is None for k in keys[p.row.line]}
        stored = {
            ref: key
            for ref, key in uow.securities.match_keys(active_only=False).items()
            if key in wanted or _any_date(key) in wanted
        }
        amounts = uow.securities.amounts_of(sorted(stored))
        reference_of = {
            (key, amounts[ref]): ref
            for ref in sorted(amounts, reverse=True)
            for key in (stored[ref], _any_date(stored[ref]))
        }

        found = []
        for plan in ready:
            if plan.reference_id:
                continue
            line, amount = plan.row.line, plan.row.values["amount"]
            ref = next(
                (reference_of[k, amount] for k in keys[line] if (k, amount) in reference_of), None
            )
            other = first_line[line]
            if other == line:
                other = dated_line.get((keys[line][0], amount), line)
            if ref:
                found.append(ImportMessage(
                    ImportMessageCode.SAME_AS_EXISTING,
                    f"Line {line}: the same as {ref}, which is already in the list",
                    line, reference_id=ref,
                ))
            elif other != line:
                found.append(ImportMessage(
                    ImportMessageCode.SAME_AS_ROW, f"Line {line}: the same as line {other}",
                    line, other_line=other,
                ))
        return found

    @staticmethod
    def _already_waiting(
        uow, plans: list[_Plan], ledger: dict[str, Security | None]
    ) -> list[ImportMessage]:
        """The rows that replace an entry whose earlier replacement is not decided yet."""
        replaces = [p for p in plans if not p.problems and ledger.get(p.reference_id)]
        if not replaces:
            return []
        waiting = uow.reports.get_pending_reference_ids(CalculationMode.REPLACE)
        return [
            ImportMessage(
                ImportMessageCode.REPLACEMENT_WAITING,
                f"Line {p.row.line}: a replacement of {p.reference_id} already waits for approval",
                p.row.line, "reference_id", reference_id=p.reference_id,
            )
            for p in replaces
            if p.reference_id in waiting
        ]

    # --- the API's rules ------------------------------------------------------

    @staticmethod
    def _read_ledger(uow, plans: list[_Plan]) -> dict[str, Security | None]:
        """The security each row's explicit id names now (None: no security holds it)."""
        return {
            plan.reference_id: uow.securities.get_by_reference_id(plan.reference_id)
            for plan in plans
            if plan.reference_id and not plan.problems
        }

    def _apply_rules(self, uow, plans: list[_Plan], ledger: dict[str, Security | None]) -> None:
        """Turn each row the API's rules refuse into a problem of that row (so preview and commit
        count it as invalid and commit skips it). It only reads, and reads each month's counter
        once, before any write: a later row of the file is judged on the same counter."""
        rules = self._rules
        if not (
            rules.refuse_retired_ids
            or rules.refuse_archived
            or rules.bound_values
        ):
            return
        counters: dict[str, int | None] = {}
        for plan in plans:
            if plan.problems:
                continue
            if rules.bound_values:
                self._check_bounds(plan)
                if plan.problems:
                    continue
            ref = plan.reference_id
            if not ref:
                continue
            found = ledger.get(ref)
            if found is not None:
                if rules.refuse_archived and not found.is_active:
                    plan.add_problem(
                        ImportMessageCode.SECURITY_NOT_ACTIVE,
                        "this security is archived (paid off) and cannot be replaced",
                        "reference_id",
                    )
            elif rules.refuse_retired_ids:
                year, month, order = self._ref_id_service.parse(ref)
                key = self._ref_id_service.year_month_key(year, month)
                if key not in counters:
                    counters[key] = uow.security_meta.get_last_order(key)
                last = counters[key]
                if last is not None and order <= last:
                    plan.add_problem(
                        ImportMessageCode.REFERENCE_ID_RETIRED,
                        "this reference_id belonged to a security that was deleted; "
                        "it is not issued again",
                        "reference_id",
                    )

    def _check_bounds(self, plan: _Plan) -> None:
        """A value no security could hold, by the bounds of the security write routes (never echoed)."""
        values = plan.row.values
        out_of_range = ImportMessageCode.VALUE_OUT_OF_RANGE
        for name in ("borrower_name", "borrower_group", "depositor_name", "depositor_group"):
            if len(values[name] or "") > MAX_TEXT_LENGTH:
                plan.add_problem(out_of_range, f"{name} is too long", name)
            if CONTROL_CHARACTER.search(values[name] or ""):
                # A name is one line of text. A control character cannot be written to an XLSX
                # cell (it broke every export, S4) and a line break splits a CSV row.
                plan.add_problem(
                    ImportMessageCode.VALUE_HAS_CONTROL_CHARACTER,
                    f"{name} has a control character",
                    name,
                )
        if values["amount"] is not None and values["amount"] > MAX_AMOUNT:
            plan.add_problem(out_of_range, "amount is too large", "amount")
        for name in ("giving_date", "due_date"):
            value = values[name]
            if value is not None and not FIRST_DATE <= value <= LAST_DATE:
                plan.add_problem(out_of_range, f"{name} is outside 1900 to 2200", name)
        ref = plan.reference_id
        if ref and len(ref) > MAX_REFERENCE_LENGTH:
            plan.add_problem(out_of_range, "reference_id is out of range", "reference_id")
        elif ref:
            year, month, order = self._ref_id_service.parse(ref)
            if not (1900 <= year <= 2200 and 1 <= month <= 12 and order <= MAX_ORDER):
                plan.add_problem(out_of_range, "reference_id is out of range", "reference_id")

    @staticmethod
    def _replace_report(
        queued: list[_Plan], ledger: dict[str, Security | None], today: date,
        list_name: ReportList,
    ) -> GenerateReportDTO:
        """One REPLACE report: a record per row, holding the PROPOSED values. The security itself
        changes only when the owner approves (`ApproveReport`)."""
        records = []
        for plan in queued:
            values = plan.row.values
            records.append(
                ReportRecordDTO(
                    id=None,
                    report_id="",
                    reference_id=plan.reference_id,
                    borrower_name=values["borrower_name"],
                    depositor_name=values["depositor_name"] or "",
                    depositor_group=values["depositor_group"],
                    amount=values["amount"],
                    giving_date=values["giving_date"] or today,
                    due_date=values["due_date"],
                    extension_period=0,
                    extension_period_unit=ExtensionPeriodUnit.MONTHS,
                    interest_rate=Decimal("0"),
                    commission_rate=Decimal("0"),
                    tds_flag=False,
                    interest_amount=None,
                    commission_amount=None,
                    tds_amount=None,
                    chq_amount=None,
                    post_extension_giving_date=None,
                    post_extension_due_date=None,
                    paidoff_date=None,
                    borrower_group=values["borrower_group"] or "",
                    due_period=None,
                )
            )
        return GenerateReportDTO(
            mode=CalculationMode.REPLACE,
            list_name=list_name,
            records=records,
            actor=ReportActor.FORM,
        )

    # --- helpers ------------------------------------------------------------

    @staticmethod
    def _matches_approval(ref_id: str, existing, approved: Mapping[str, int]) -> bool:
        """A row named by id is inserted when the owner saw it as new and
        replaces a security only when that is the security the owner saw."""
        if existing is None:
            return ref_id not in approved
        return approved.get(ref_id) == existing.id

    @staticmethod
    def _save_failed(uow, plan: _Plan, row_count: int, exc: Exception) -> ImportResultDTO:
        uow.rollback()
        # Type name only: str(exc) can carry names or amounts.
        message = (
            f"Nothing was imported: line {plan.row.line} could not be saved "
            f"({type(exc).__name__})."
        )
        return ImportResultDTO(
            inserted=0, updated=0, skipped=row_count, errors=[message],
            error_items=[ImportMessage(
                ImportMessageCode.ROW_SAVE_FAILED, message, plan.row.line, None,
            )],
            rolled_back=True,
        )

    @staticmethod
    def _report_failed(uow, row_count: int, exc: Exception) -> ImportResultDTO:
        uow.rollback()
        message = (
            "Nothing was imported: the approval request for the replaced securities could not be "
            f"saved ({type(exc).__name__})."
        )
        return ImportResultDTO(
            inserted=0, updated=0, skipped=row_count, errors=[message],
            error_items=[ImportMessage(ImportMessageCode.ROW_SAVE_FAILED, message)],
            rolled_back=True,
        )

    @staticmethod
    def _ledger_busy(row_count: int) -> ImportResultDTO:
        """The lock was not free in time: nothing was read or written. No raw error text (Q61)."""
        message = (
            "The ledger is busy with another change. Nothing was imported. "
            "Try again in a moment."
        )
        return ImportResultDTO(
            inserted=0, updated=0, skipped=row_count, errors=[message],
            error_items=[ImportMessage(ImportMessageCode.LEDGER_BUSY, message)],
            rolled_back=True,
        )

    @staticmethod
    def _ledger_changed(uow, plan: _Plan, row_count: int) -> ImportResultDTO:
        uow.rollback()
        message = str(LedgerChangedSincePreviewError(plan.row.line))
        return ImportResultDTO(
            inserted=0, updated=0, skipped=row_count, errors=[message],
            error_items=[ImportMessage(
                ImportMessageCode.LEDGER_CHANGED, message, plan.row.line, "reference_id",
            )],
            rolled_back=True,
        )

    def _plan(self, parsed: ParsedFile) -> list[_Plan]:
        first_line_of: dict[str, int] = {}
        plans: list[_Plan] = []
        for row in parsed.rows:
            plan = _Plan(
                row=row, reference_id=row.values["reference_id"],
                problems=list(row.errors), notes=list(row.notes),
                problem_items=list(row.error_items), note_items=list(row.note_items),
            )
            if not row.values["borrower_name"]:
                plan.add_problem(
                    ImportMessageCode.REQUIRED_BLANK, "borrower_name is blank",
                    "borrower_name", first=True,
                )
            ref_id = plan.reference_id
            spelled = (ref_id or "").upper().replace("-", "_")  # N1: any spelling of the shape
            if spelled and self._other_ids.matches(spelled):
                plan.add_problem(
                    ImportMessageCode.REFERENCE_ID_OTHER_LIST,
                    "this reference_id belongs to the other list",
                    "reference_id",
                )
                plan.reference_id = None
            elif ref_id and not self._ref_id_service.matches(ref_id):
                # Legacy/free-text ids are replaced, not rejected (REQUIREMENTS:
                # import of reference_ids in a different format).
                plan.add_note(
                    ImportMessageCode.LEGACY_REFERENCE_ID,
                    f"reference_id '{ref_id}' is not in YYYY_MM_NNN form; "
                    "a new one will be assigned",
                    "reference_id",
                )
                plan.reference_id = None
            elif ref_id in first_line_of:
                plan.add_problem(
                    ImportMessageCode.REFERENCE_ID_REPEATED,
                    f"reference_id {ref_id} is also on line {first_line_of[ref_id]}",
                    "reference_id",
                )
            elif ref_id:
                first_line_of[ref_id] = row.line
            plans.append(plan)
        return plans

    def _save(
        self, uow, plan: _Plan, existing, today: date, now: datetime,
        approved: Mapping[str, int],
    ) -> None:
        """Save one row. A row without its own id is minted one; if another
        writer takes that id first, mint the next free one and try again.

        Only a row whose id already named a security, and only when the owner
        chose to overwrite, replaces anything. A new row is inserted, so a
        security another writer commits under the same id after the read is a
        clash that undoes the import, never a silent overwrite (#83)."""
        if plan.reference_id:
            security = self._security(plan.row.values, plan.reference_id, existing, today, now)
            if existing:
                # The id the owner approved, not the one read a moment ago.
                security.id = approved[plan.reference_id]
                uow.securities.replace(plan.reference_id, security)
            else:
                uow.securities.add(security)
            return
        for attempt in range(MAX_MINT_ATTEMPTS):
            ref_id = self._mint_reference_id(uow, today)
            try:
                uow.securities.add(self._security(plan.row.values, ref_id, existing, today, now))
                return
            except DuplicateReferenceIdError:
                if attempt == MAX_MINT_ATTEMPTS - 1:
                    raise

    def _mint_reference_id(self, uow, today: date) -> str:
        # Same skip-ahead as CreateSecurity.stage: never mint an id a security holds.
        key = self._ref_id_service.year_month_key(today.year, today.month)
        last = uow.security_meta.get_last_order(key)
        order = 1 if last is None else last + 1
        ref_id = self._ref_id_service.build(today.year, today.month, order)
        while uow.securities.get_by_reference_id(str(ref_id)) is not None:
            order += 1
            ref_id = self._ref_id_service.build(today.year, today.month, order)
        uow.security_meta.raise_last_order(key, order)
        return str(ref_id)

    def _advance_counter(self, uow, ref_id: str) -> None:
        """An explicit id moves its month's counter forward, so the next
        minted id in that month starts after it."""
        year, month, order = self._ref_id_service.parse(ref_id)
        key = self._ref_id_service.year_month_key(year, month)
        uow.security_meta.raise_last_order(key, order)

    @staticmethod
    def _security(values: dict, ref_id: str, existing, today: date, now: datetime) -> Security:
        giving_date = values["giving_date"] or today
        return Security(
            id=existing.id if existing else None,
            reference_id=ReferenceId(ref_id),
            borrower_name=values["borrower_name"],
            borrower_group=values["borrower_group"] or "",
            depositor_name=values["depositor_name"] or "",
            depositor_group=values["depositor_group"],
            amount=Money(values["amount"]),
            giving_date=giving_date,
            due_period=None,
            due_date=values["due_date"],
            status=StatusEngine.compute(giving_date, values["due_date"], today),
            is_active=True,
            created_at=existing.created_at if existing else now,
            updated_at=now,
        )


def _any_date(key: tuple) -> tuple:
    """A `match_keys` key without its giving date."""
    borrower, depositor, _, due_date = key
    return borrower, depositor, None, due_date


def _file_error_items(parsed: ParsedFile) -> list[ImportMessage]:
    if not parsed.file_error_code:
        return []
    return [ImportMessage(parsed.file_error_code, parsed.file_error)]


def _summarise_note_items(plans: list[_Plan]) -> list[ImportMessage]:
    """Same grouping as `_summarise_notes`: one item per distinct note."""
    grouped: dict[str, list[ImportMessage]] = {}
    for plan in plans:
        if plan.problems:
            continue
        for text, item in zip(plan.notes, plan.note_items, strict=True):
            grouped.setdefault(text, []).append(item)
    out = []
    for text, items in grouped.items():
        if len(items) == 1:
            out.append(items[0])
        else:
            out.append(ImportMessage(
                items[0].code, f"{text} ({len(items)} rows)", None, items[0].field,
            ))
    return out


def _summarise_notes(plans: list[_Plan]) -> list[str]:
    """One line per distinct note; a note shared by many rows is counted."""
    lines_of: dict[str, list[int]] = {}
    for plan in plans:
        if plan.problems:
            continue
        for note in plan.notes:
            lines_of.setdefault(note, []).append(plan.row.line)
    return [
        f"Line {lines[0]}: {note}" if len(lines) == 1 else f"{note} ({len(lines)} rows)"
        for note, lines in lines_of.items()
    ]
