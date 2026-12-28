"""Saved report setups (Q238): the inputs of a report under a name, so that the same report is one
choice the next time. The rates of a new report still start empty (Q115): a person chooses a setup
and sees its rates before anything is sent. A name is used once in each list.
"""

from __future__ import annotations

from collections.abc import Callable

from finhive_app.application.write_lock import lock_for_write
from finhive_app.domain.entities.report_setup import ReportSetup, SetupInputs
from finhive_app.domain.value_objects.status import ReportList

MAX_SETUPS = 100


class SetupRefused(Exception):
    """`code`: `name_required`, `setup_exists`, `too_many_setups` or `not_found`. Never a name."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ListReportSetups:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self) -> list[ReportSetup]:
        with self._uow_factory() as uow:
            return sorted(uow.report_setups.get_all(), key=lambda s: s.name.casefold())


class SaveReportSetup:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(
        self, list_name: ReportList, name: str, inputs: SetupInputs, *, replace: bool = False
    ) -> ReportSetup:
        name = " ".join(name.split())
        if not name:
            raise SetupRefused("name_required")
        with self._uow_factory() as uow:
            lock_for_write(uow)
            setups = uow.report_setups.get_all()
            same = next(
                (
                    s
                    for s in setups
                    if s.list_name == list_name and s.name.casefold() == name.casefold()
                ),
                None,
            )
            if same is not None and not replace:
                raise SetupRefused("setup_exists")
            if same is None and len(setups) >= MAX_SETUPS:
                raise SetupRefused("too_many_setups")
            saved = (
                uow.report_setups.add(list_name, name, inputs)
                if same is None
                else uow.report_setups.replace(same.id, name, inputs)
            )
            uow.commit()
            return saved


class RemoveReportSetup:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, setup_id: int) -> None:
        with self._uow_factory() as uow:
            lock_for_write(uow)
            if not uow.report_setups.remove(setup_id):
                raise SetupRefused("not_found")
            uow.commit()
