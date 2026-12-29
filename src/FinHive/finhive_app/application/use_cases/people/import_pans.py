"""Import a sheet of Party and PAN (Q215, Q216, Q221).

The preview sorts every row, and nothing is written:

- ready: the same name, a good PAN, nothing in the way;
- held: the owner decides row by row. A near name, a PAN that differs from the saved one, two PANs
  for one name, or a PAN somebody else has. A wrong format is held too, and can only be mended in
  the file;
- not found: the name is in neither list. It is listed to add by hand; its PAN is dropped here and
  goes nowhere.

The commit reads the file again under the write lock. If it would sort any row in another way than
the preview showed, nothing is written.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field

from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.interfaces.spreadsheet import (
    ImportMessageCode,
    ParsedRow,
    SpreadsheetReader,
    SpreadsheetSource,
)
from finhive_app.application.use_cases.people.pans import Person, read_people, store_pan
from finhive_app.application.write_lock import lock_for_write
from finhive_app.domain.services.people import NearNames, person_key
from finhive_app.domain.value_objects.pan import mask_pan, parse_pan

# Why a row is held.
WRONG_FORMAT = "wrong_format"
NEAR_NAME = "near_name"
DIFFERS_FROM_SAVED = "differs_from_saved"
TWO_PANS_FOR_ONE_NAME = "two_pans_for_one_name"
PAN_USED_BY_OTHER = "pan_used_by_other"


@dataclass
class PanRow:
    line: int
    party: str  # as the file has it
    person: str  # the name in FinHive it would go to
    pan: str | None = field(repr=False)
    reasons: list[str] = field(default_factory=list)
    saved_masked: str | None = None  # the PAN it would replace

    @property
    def masked(self) -> str | None:
        return mask_pan(self.pan) if self.pan else None

    @property
    def can_accept(self) -> bool:
        return self.pan is not None


@dataclass
class PanSort:
    ready: list[PanRow] = field(default_factory=list)
    held: list[PanRow] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    already_saved: int = 0
    no_name: int = 0

    def fingerprint(self) -> int:
        """A number that changes when any row would be treated in another way."""
        parts = [
            repr((kind, r.line, r.person, r.pan, r.reasons, r.saved_masked))
            for kind, rows in (("ready", self.ready), ("held", self.held))
            for r in rows
        ]
        parts.append(repr((self.not_found, self.already_saved, self.no_name)))
        return int.from_bytes(hashlib.sha256("\n".join(parts).encode()).digest()[:8], "big")


def sort_rows(rows: list[ParsedRow], people: dict[str, Person]) -> PanSort:
    result = PanSort()
    near = NearNames(people)
    found: list[tuple[PanRow, str]] = []
    missing: dict[str, str] = {}
    for row in rows:
        party = " ".join(str(row.values.get("party") or "").split())
        if not party:
            result.no_name += 1
            continue
        key = person_key(party)
        hit = key if key in people else near.find(key)
        if hit is None:
            missing.setdefault(key, party)
            continue
        sorted_row = PanRow(row.line, party, people[hit].name, parse_pan(row.values.get("pan")))
        if sorted_row.pan is None:
            sorted_row.reasons.append(WRONG_FORMAT)
        if hit != key:
            sorted_row.reasons.append(NEAR_NAME)
        found.append((sorted_row, hit))
    result.not_found = sorted(missing.values(), key=person_key)

    pans_of: dict[str, set[str]] = {}
    holders: dict[str, set[str]] = {}
    for row, key in found:
        if row.pan:
            pans_of.setdefault(key, set()).add(row.pan)
            holders.setdefault(row.pan, set()).add(key)
    for key, person in people.items():
        if person.held:
            holders.setdefault(person.held.pan, set()).add(key)

    seen: set[tuple[str, str]] = set()
    for row, key in found:
        saved = people[key].held
        if row.pan is not None:
            if (key, row.pan) in seen:
                continue  # the same line twice in the file
            seen.add((key, row.pan))
            if len(pans_of[key]) > 1:
                row.reasons.append(TWO_PANS_FOR_ONE_NAME)
            if saved and saved.pan == row.pan and row.reasons in ([], [NEAR_NAME]):
                result.already_saved += 1
                continue
            if saved and saved.pan != row.pan:
                row.reasons.append(DIFFERS_FROM_SAVED)
                row.saved_masked = mask_pan(saved.pan)
            if holders[row.pan] - {key}:
                row.reasons.append(PAN_USED_BY_OTHER)
        (result.held if row.reasons else result.ready).append(row)
    return result


class PanFileUnreadable(Exception):
    def __init__(self, code: ImportMessageCode) -> None:
        super().__init__(code.value)
        self.code = code


class PanImportRefused(Exception):
    """`code`: `ledger_changed`, `row_cannot_be_accepted` or `one_pan_per_person`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PanImportResult:
    added: int
    changed: int
    left_out: int


class ImportPans:
    def __init__(self, uow_factory: Callable, reader: SpreadsheetReader, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._reader = reader
        self._clock = clock

    def _rows(self, source: SpreadsheetSource) -> list[ParsedRow]:
        parsed = self._reader.read(source)
        if parsed.file_error:
            raise PanFileUnreadable(parsed.file_error_code or ImportMessageCode.FILE_UNREADABLE)
        return parsed.rows

    def preview(self, source: SpreadsheetSource) -> PanSort:
        rows = self._rows(source)
        with self._uow_factory() as uow:
            return sort_rows(rows, read_people(uow))

    def commit(
        self, source: SpreadsheetSource, fingerprint: int, accepted: set[int], user_id: str
    ) -> PanImportResult:
        """Save the ready rows, and the held rows whose lines the owner accepted."""
        rows = self._rows(source)
        with self._uow_factory() as uow:
            lock_for_write(uow)
            people = read_people(uow)
            result = sort_rows(rows, people)
            if result.fingerprint() != fingerprint:
                raise PanImportRefused("ledger_changed")
            held = {r.line: r for r in result.held if r.can_accept}
            if not accepted <= held.keys():
                raise PanImportRefused("row_cannot_be_accepted")
            chosen = [*result.ready, *(held[line] for line in sorted(accepted))]
            keys = [person_key(r.person) for r in chosen]
            if len(set(keys)) != len(keys):
                raise PanImportRefused("one_pan_per_person")
            changed = sum(1 for key in keys if people[key].held)
            for row, key in zip(chosen, keys, strict=True):
                store_pan(uow, people[key], row.pan, self._clock, user_id)
            uow.commit()
        return PanImportResult(
            added=len(chosen) - changed,
            changed=changed,
            left_out=len(result.held) - len(accepted),
        )
