from __future__ import annotations

from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from loan_manager.domain.repositories.security_meta_repository import ISecurityMetaRepository
from loan_manager.infrastructure.database.blind_index_sync import checked_update
from loan_manager.infrastructure.database.models import ReportMetaModel, SecurityMetaModel


class SqlAlchemySecurityMetaRepository(ISecurityMetaRepository):
    def __init__(self, session: Session, model: type = SecurityMetaModel) -> None:
        """`model` is the counter table: the securities' (`security_meta`) or the deposits'."""
        self._session = session
        self._model = model

    def get_last_order(self, year_month: str) -> Optional[int]:
        model = (
            self._session.query(self._model)
            .filter(self._model.year_month == year_month)
            .first()
        )
        if model is None:
            return None
        return model.last_order

    def set_last_order(self, year_month: str, order: int) -> None:
        model = (
            self._session.query(self._model)
            .filter(self._model.year_month == year_month)
            .first()
        )
        if model:
            model.last_order = order
        else:
            model = self._model(year_month=year_month, last_order=order)
            self._session.add(model)
        self._session.flush()


    def raise_last_order(self, year_month: str, order: int) -> None:
        """The counter becomes at least `order`; a lower or equal `order` changes nothing.

        One guarded UPDATE (`WHERE last_order < :order`), so two writers can never lower it,
        even where their reads are stale. A month with no row yet gets one; a writer that
        loses the race to insert it raises the winner's row instead."""
        raised = checked_update(
            self._session.query(self._model).filter(
                self._model.year_month == year_month, self._model.last_order < order
            ),
            {"last_order": order},
            synchronize_session="fetch",
        )
        if raised:
            self._session.flush()
            return
        exists = (
            self._session.query(self._model.year_month)
            .filter(self._model.year_month == year_month)
            .first()
        )
        if exists is not None:
            return  # already at or above `order`
        try:
            with self._session.begin_nested():
                self._session.add(self._model(year_month=year_month, last_order=order))
                self._session.flush()
        except IntegrityError:  # another writer made the row first: raise theirs
            self.raise_last_order(year_month, order)


class SqlAlchemyReportMetaRepository:
    """Report meta repository for tracking report order counters."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_last_order(self, report_date: str) -> Optional[int]:
        model = (
            self._session.query(ReportMetaModel)
            .filter(ReportMetaModel.report_date == report_date)
            .first()
        )
        if model is None:
            return None
        return model.last_order

    def set_last_order(self, report_date: str, order: int) -> None:
        model = (
            self._session.query(ReportMetaModel)
            .filter(ReportMetaModel.report_date == report_date)
            .first()
        )
        if model:
            model.last_order = order
        else:
            model = ReportMetaModel(report_date=report_date, last_order=order)
            self._session.add(model)
        self._session.flush()
