from __future__ import annotations

from datetime import date, datetime

from sqlalchemy.orm import Session

from loan_manager.domain.entities.security import Security
from loan_manager.domain.repositories.history_repository import ISecurityHistoryRepository
from loan_manager.infrastructure.database.models import SecurityHistoryModel


class SqlAlchemySecurityHistoryRepository(ISecurityHistoryRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    def archive(self, security: Security, paidoff_date: date) -> None:
        """Archive a security to the history table."""
        history = SecurityHistoryModel(
            reference_id=str(security.reference_id),
            borrower_name=security.borrower_name,
            borrower_group=security.borrower_group,
            depositor_name=security.depositor_name,
            depositor_group=security.depositor_group,
            amount=int(security.amount),
            giving_date=security.giving_date,
            due_date=security.due_date,
            paidoff_date=paidoff_date,
            archived_at=datetime.now(),
        )
        self._session.add(history)
        self._session.flush()
