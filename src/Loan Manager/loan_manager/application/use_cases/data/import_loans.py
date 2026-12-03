from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime

from loan_manager.application.dtos.import_dto import ImportPreviewDTO, ImportResultDTO
from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.interfaces.spreadsheet import (
    MAX_MINT_ATTEMPTS,
    DuplicateReferenceIdError,
    ImportMessage,
    ImportMessageCode,
    ParsedFile,
    ParsedRow,
    SpreadsheetReader,
    SpreadsheetSource,
)
from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.errors import LedgerChangedSincePreviewError
from loan_manager.domain.repositories.loan_repository import LoanNotFoundError
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import REFERENCE_ID_PATTERN, ReferenceId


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


class ImportLoans:
    """Preview and commit share one check (`_plan`), so the preview's
    "ready / will be skipped" counts are exactly what commit does."""

    def __init__(
        self, uow_factory: Callable, reader: SpreadsheetReader, clock: Clock | None = None
    ) -> None:
        self._uow_factory = uow_factory
        self._reader = reader
        self._ref_id_service = ReferenceIdService()
        self._clock = clock or SystemClock()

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
            for plan in plans:
                if plan.problems:
                    continue
                found = (
                    uow.loans.get_by_reference_id(plan.reference_id) if plan.reference_id else None
                )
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
        preview's `overwrite_ids`). Only those loans are replaced, and only
        while they are still the loans the owner saw. A row shown as new
        is only ever inserted. If the loan book no longer matches (a new row's
        id now exists, an approved loan is gone or is another loan), nothing
        is written. None means nothing was approved. With
        `overwrite_existing=False` a row whose id exists is skipped.

        (#83: the overwrite used to follow whatever the book held at commit
        time, so a loan another writer created during the preview was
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
        errors = [plan.message() for plan in plans if plan.problems]
        error_items = [item for plan in plans if plan.problems for item in plan.problem_items]
        skipped += len(errors)

        # Rows carrying their own reference_id go first, so an id minted for
        # a row without one can never land on an id a later row names.
        ready = sorted((p for p in plans if not p.problems), key=lambda p: p.reference_id is None)
        with self._uow_factory() as uow:
            for plan in ready:
                existing = (
                    uow.loans.get_by_reference_id(plan.reference_id) if plan.reference_id else None
                )
                if existing and not overwrite_existing:
                    skipped += 1
                    continue
                if plan.reference_id and not self._matches_approval(
                    plan.reference_id, existing, approved
                ):
                    return self._ledger_changed(uow, plan, len(plans))
                if plan.reference_id:
                    self._advance_counter(uow, plan.reference_id)

                try:
                    self._save(uow, plan, existing, today, now, approved)
                except (LoanNotFoundError, DuplicateReferenceIdError) as exc:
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
            uow.commit()

        return ImportResultDTO(
            inserted=inserted, updated=updated, skipped=skipped,
            errors=errors, error_items=error_items,
        )

    # --- helpers ------------------------------------------------------------

    @staticmethod
    def _matches_approval(ref_id: str, existing, approved: Mapping[str, int]) -> bool:
        """A row named by id is inserted when the owner saw it as new and
        replaces a loan only when that is the loan the owner saw."""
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

    @staticmethod
    def _plan(parsed: ParsedFile) -> list[_Plan]:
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
            if ref_id and not REFERENCE_ID_PATTERN.match(ref_id):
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

        Only a row whose id already named a loan, and only when the owner
        chose to overwrite, replaces anything. A new row is inserted, so a
        loan another writer commits under the same id after the read is a
        clash that undoes the import, never a silent overwrite (#83)."""
        if plan.reference_id:
            loan = self._loan(plan.row.values, plan.reference_id, existing, today, now)
            if existing:
                # The id the owner approved, not the one read a moment ago.
                loan.id = approved[plan.reference_id]
                uow.loans.replace(plan.reference_id, loan)
            else:
                uow.loans.add(loan)
            return
        for attempt in range(MAX_MINT_ATTEMPTS):
            ref_id = self._mint_reference_id(uow, today)
            try:
                uow.loans.add(self._loan(plan.row.values, ref_id, existing, today, now))
                return
            except DuplicateReferenceIdError:
                if attempt == MAX_MINT_ATTEMPTS - 1:
                    raise

    def _mint_reference_id(self, uow, today: date) -> str:
        # Same skip-ahead as CreateLoan.stage: never mint an id a loan holds.
        key = self._ref_id_service.year_month_key(today.year, today.month)
        last = uow.loan_meta.get_last_order(key)
        order = 1 if last is None else last + 1
        ref_id = ReferenceId.build(today.year, today.month, order)
        while uow.loans.get_by_reference_id(str(ref_id)) is not None:
            order += 1
            ref_id = ReferenceId.build(today.year, today.month, order)
        uow.loan_meta.set_last_order(key, order)
        return str(ref_id)

    def _advance_counter(self, uow, ref_id: str) -> None:
        """An explicit id moves its month's counter forward, so the next
        minted id in that month starts after it."""
        year, month, order = self._ref_id_service.parse(ref_id)
        key = self._ref_id_service.year_month_key(year, month)
        last = uow.loan_meta.get_last_order(key)
        if last is None or order > last:
            uow.loan_meta.set_last_order(key, order)

    @staticmethod
    def _loan(values: dict, ref_id: str, existing, today: date, now: datetime) -> Loan:
        giving_date = values["giving_date"] or today
        return Loan(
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
