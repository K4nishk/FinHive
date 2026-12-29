"""The people of both lists and their PANs (Q215 to Q217, Q221).

A person is a borrower or depositor name of an active security or deposit; the same name in both
lists is one person with one PAN. Everybody signed in may see who has a PAN, masked. A bookkeeper may
add a person with a PAN, or a PAN to a person with none (Q226), and show one (Q237). Only the owner
changes or removes one (the routes check it), and each of those writes its line in
`pan_events` in the same transaction: a PAN that could not be recorded is not shown.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from finhive_app.application.errors import StaleVersionError
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.write_lock import lock_for_write
from finhive_app.domain.entities.person_pan import PanAction, PanEvent, PersonPan
from finhive_app.domain.services.people import NearNames, person_key
from finhive_app.domain.value_objects.pan import mask_pan, parse_pan
from finhive_app.domain.value_objects.status import ReportList


class PanRefused(Exception):
    """`code`: `pan_invalid`, `name_required`, `person_not_found`, `person_exists`,
    `pan_used_by_other` or `owner_only`. Never a name or a PAN."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Person:
    name: str
    roles: set[str] = field(default_factory=set)
    lists: set[str] = field(default_factory=set)
    held: PersonPan | None = None


def read_people(uow) -> dict[str, Person]:
    """Everybody, by `person_key`. A person whose last row is gone stays while a PAN is held."""
    people: dict[str, Person] = {}
    for list_name, records in (
        (ReportList.SECURITIES, uow.securities),
        (ReportList.DEPOSITS, uow.deposits),
    ):
        for record in records.get_all_active():
            for role in ("borrower", "depositor"):
                name = getattr(record, f"{role}_name")
                person = people.setdefault(person_key(name), Person(" ".join(name.split())))
                person.roles.add(role)
                person.lists.add(list_name.value)
    for held in uow.people.get_all():
        people.setdefault(person_key(held.name), Person(held.name)).held = held
    return people


@dataclass(frozen=True)
class PersonDTO:
    name: str
    roles: list[str]
    lists: list[str]
    person_id: int | None
    pan_masked: str | None
    row_version: int | None


class ListPeople:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self) -> list[PersonDTO]:
        with self._uow_factory() as uow:
            people = read_people(uow)
        return [
            PersonDTO(
                name=p.name,
                roles=sorted(p.roles),
                lists=sorted(p.lists, reverse=True),  # Securities, then Deposits
                person_id=p.held.id if p.held else None,
                pan_masked=mask_pan(p.held.pan) if p.held else None,
                row_version=p.held.row_version if p.held else None,
            )
            for _, p in sorted(people.items())
        ]


def _utc(clock: Clock):
    return clock.now().replace(tzinfo=None)  # the ledger's date-times are UTC, naive


def store_pan(uow, person: Person, pan: str, clock: Clock, user_id: str) -> PersonPan:
    """Add or change one PAN and record it. The caller holds the write lock and commits."""
    if person.held is None:
        saved, action = uow.people.add(person.name, pan), PanAction.ADDED
    else:
        saved = uow.people.change(person.held.id, pan, person.held.row_version)
        action = PanAction.CHANGED
    uow.people.record(PanEvent(_utc(clock), saved.id, action, user_id, saved.name))
    person.held = saved
    return saved


class SavePan:
    def __init__(self, uow_factory: Callable, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    def execute(
        self,
        name: str,
        pan_text: str,
        expected_version: int | None,
        user_id: str,
        *,
        allow_shared: bool = False,
        add_only: bool = False,
    ) -> PersonPan:
        """`expected_version` is the version the caller saw, None when they saw no PAN. `add_only`
        (a bookkeeper) may not change a PAN, nor save one that another person has."""
        if add_only and (allow_shared or expected_version is not None):
            raise PanRefused("owner_only")
        pan = parse_pan(pan_text)
        if pan is None:
            raise PanRefused("pan_invalid")
        with self._uow_factory() as uow:
            lock_for_write(uow)
            people = read_people(uow)
            person = people.get(person_key(name))
            if person is None:
                raise PanRefused("person_not_found")
            current = person.held.row_version if person.held else None
            if current != expected_version:
                raise StaleVersionError(current or 0)
            if person.held and person.held.pan == pan:
                return person.held
            if not allow_shared and any(
                p.held and p.held.pan == pan for p in people.values() if p is not person
            ):
                raise PanRefused("pan_used_by_other")
            saved = store_pan(uow, person, pan, self._clock, user_id)
            uow.commit()
            return saved


@dataclass(frozen=True)
class PersonAdded:
    saved: PersonPan | None = None
    close_name: str | None = None  # nothing was saved: ask whether this is somebody else


class AddPerson:
    """A new person with their PAN, who may be in neither list (Q226)."""

    def __init__(self, uow_factory: Callable, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    def execute(
        self,
        name: str,
        pan_text: str,
        user_id: str,
        *,
        accept_close: bool = False,
        allow_shared: bool = False,
    ) -> PersonAdded:
        name = " ".join(name.split())
        key = person_key(name)
        if not key:
            raise PanRefused("name_required")
        pan = parse_pan(pan_text)
        if pan is None:
            raise PanRefused("pan_invalid")
        with self._uow_factory() as uow:
            lock_for_write(uow)
            people = read_people(uow)
            if key in people:
                raise PanRefused("person_exists")
            close = None if accept_close else NearNames(people).find(key)
            if close is not None:
                return PersonAdded(close_name=people[close].name)
            if not allow_shared and any(p.held and p.held.pan == pan for p in people.values()):
                raise PanRefused("pan_used_by_other")
            saved = store_pan(uow, Person(name), pan, self._clock, user_id)
            uow.commit()
            return PersonAdded(saved=saved)


class RevealPan:
    def __init__(self, uow_factory: Callable, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    def execute(self, person_id: int, user_id: str) -> str:
        with self._uow_factory() as uow:
            lock_for_write(uow)
            held = uow.people.get(person_id)
            if held is None:
                raise PanRefused("person_not_found")
            uow.people.record(
                PanEvent(_utc(self._clock), held.id, PanAction.REVEALED, user_id, held.name)
            )
            uow.commit()  # recorded first: if this fails, the PAN is not shown
            return held.pan


class RemovePan:
    def __init__(self, uow_factory: Callable, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    def execute(self, person_id: int, expected_version: int, user_id: str) -> None:
        with self._uow_factory() as uow:
            lock_for_write(uow)
            held = uow.people.get(person_id)
            if held is None:
                raise PanRefused("person_not_found")
            uow.people.remove(person_id, expected_version)
            uow.people.record(
                PanEvent(_utc(self._clock), person_id, PanAction.REMOVED, user_id, held.name)
            )
            uow.commit()


@dataclass(frozen=True)
class PanEventDTO:
    at: object
    name: str | None  # None only on an old record (no stored name) of a removed PAN
    action: str
    user_id: str


class ListPanEvents:
    LIMIT = 200

    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self) -> list[PanEventDTO]:
        with self._uow_factory() as uow:
            names = {p.id: p.name for p in uow.people.get_all()}
            events = uow.people.recent_events(self.LIMIT)
        return [
            PanEventDTO(e.at, e.name or names.get(e.person_id), e.action.value, e.user_id)
            for e in events
        ]
