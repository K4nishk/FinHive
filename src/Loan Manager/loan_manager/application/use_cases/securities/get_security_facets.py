from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.dtos.security_read_dto import (
    DATE_FACETS,
    FACET_FIELDS,
    SecurityFacetsDTO,
)


class GetSecurityFacets:
    """The distinct values of one column of the active securities, for the grid's column filters
    (R6.1): a sorted list, or for a date column `{year: [months]}`. `GetAutocompleteValues`
    cannot serve it (text columns only, no dates, status or amounts). One read."""

    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, field: str) -> SecurityFacetsDTO:
        if field not in FACET_FIELDS:
            raise ValueError("unknown facet field")
        with self._uow_factory() as uow:
            securities = uow.securities.get_all_active(None)
        raw = [getattr(security, field) for security in securities]
        blank = any(v is None or v == "" for v in raw)
        present = [v for v in raw if v is not None and v != ""]
        if field in DATE_FACETS:
            years: dict[str, set[int]] = {}
            for d in present:
                years.setdefault(str(d.year), set()).add(d.month)
            return SecurityFacetsDTO(
                field=field,
                kind="dates",
                years={y: sorted(m) for y, m in sorted(years.items())},
                has_blank=blank,
            )
        if field == "amount":
            values: list = sorted({int(v) for v in present})
        else:
            values = sorted({v.value if hasattr(v, "value") else v for v in present})
        return SecurityFacetsDTO(field=field, kind="values", values=values, has_blank=blank)
