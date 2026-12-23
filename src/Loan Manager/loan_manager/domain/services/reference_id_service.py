from __future__ import annotations

from loan_manager.domain.value_objects.reference_id import (
    DEPOSIT_REFERENCE_ID_PATTERN,
    DEPOSIT_REFERENCE_PREFIX,
    REFERENCE_ID_PATTERN,
    ReferenceId,
)


class ReferenceIdService:
    """How one list numbers its records. This class is the Securities list;
    `DepositReferenceIdService` is the Deposits list."""

    @staticmethod
    def build(year: int, month: int, order: int) -> ReferenceId:
        return ReferenceId.build(year, month, order)

    @staticmethod
    def matches(ref_id: str) -> bool:
        """True when `ref_id` has the shape of this list's ids."""
        return REFERENCE_ID_PATTERN.match(ref_id) is not None

    @classmethod
    def next_id(cls, year: int, month: int, last_order: int | None) -> str:
        """Generate next reference ID. last_order=None means counter starts at 1."""
        order = 1 if last_order is None else last_order + 1
        return str(cls.build(year, month, order))

    @staticmethod
    def parse(ref_id: str) -> tuple[int, int, int]:
        """Parse reference ID into (year, month, order)."""
        parts = ref_id.split("_")
        if len(parts) != 3:
            raise ValueError(f"Invalid reference_id format: {ref_id!r}")
        return int(parts[0]), int(parts[1]), int(parts[2])

    @staticmethod
    def format_order(order: int) -> str:
        return f"{order:03d}" if order < 1000 else str(order)

    @staticmethod
    def year_month_key(year: int, month: int) -> str:
        return f"{year:04d}_{month:02d}"


class DepositReferenceIdService(ReferenceIdService):
    """The Deposits list: `D2026_12_1` (no zero padding, as the owner's example)."""

    @staticmethod
    def build(year: int, month: int, order: int) -> ReferenceId:
        return ReferenceId(f"{DEPOSIT_REFERENCE_PREFIX}{year:04d}_{month:02d}_{order}")

    @staticmethod
    def matches(ref_id: str) -> bool:
        return DEPOSIT_REFERENCE_ID_PATTERN.match(ref_id) is not None

    @staticmethod
    def parse(ref_id: str) -> tuple[int, int, int]:
        if not ref_id.startswith(DEPOSIT_REFERENCE_PREFIX):
            raise ValueError(f"Invalid reference_id format: {ref_id!r}")
        return ReferenceIdService.parse(ref_id[len(DEPOSIT_REFERENCE_PREFIX) :])
