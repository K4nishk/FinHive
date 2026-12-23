from abc import ABC, abstractmethod
from datetime import date

from loan_manager.domain.entities.security import Security


class ISecurityHistoryRepository(ABC):
    @abstractmethod
    def archive(self, security: Security, paidoff_date: date) -> None: ...
