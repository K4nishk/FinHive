from abc import ABC, abstractmethod
from typing import Optional


class ISecurityMetaRepository(ABC):
    @abstractmethod
    def get_last_order(self, year_month: str) -> Optional[int]: ...

    @abstractmethod
    def set_last_order(self, year_month: str, order: int) -> None: ...

    @abstractmethod
    def raise_last_order(self, year_month: str, order: int) -> None:
        """Make the counter at least `order`. It only ever goes up: a lower or equal value
        leaves it alone, so two writers can never move it back."""
