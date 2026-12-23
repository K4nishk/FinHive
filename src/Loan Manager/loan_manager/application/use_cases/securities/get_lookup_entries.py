from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.dtos.security_read_dto import (
    LOOKUP_FIELDS,
    LOOKUP_GROUP_OF,
    LookupEntryDTO,
)


class GetLookupEntries:
    """The whole value list of a lookup field, each name with its group (R1.4), in one read.
    A name under two groups is two entries. `GetAutocompleteValues` stays as it is for the
    desktop tabs."""

    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, field: str, active_only: bool = True) -> list[LookupEntryDTO]:
        if field not in LOOKUP_FIELDS:
            raise ValueError("unknown lookup field")
        with self._uow_factory() as uow:
            pairs = uow.securities.get_value_group_pairs(
                field, LOOKUP_GROUP_OF.get(field), active_only=active_only
            )
        entries = {(v.lower(), g.lower() if g else None) for v, g in pairs if v}
        return [
            LookupEntryDTO(value=v, group=g)
            for v, g in sorted(entries, key=lambda e: (e[0], e[1] or ""))
        ]
