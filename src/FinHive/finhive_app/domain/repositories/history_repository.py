from abc import ABC, abstractmethod
from datetime import date

from finhive_app.domain.entities.security import Security


class ISecurityHistoryRepository(ABC):
    @abstractmethod
    def archive(self, security: Security, paidoff_date: date) -> None: ...
