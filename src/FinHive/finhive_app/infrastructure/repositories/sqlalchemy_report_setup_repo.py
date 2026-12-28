"""`report_setups` (Alembic 0023). The caller holds the ledger's write lock for every write, which is
what keeps a name once per list: the name is ciphertext, so the database cannot."""

from __future__ import annotations

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from finhive_app.domain.entities.report_setup import ReportSetup, SetupInputs
from finhive_app.domain.repositories.report_setup_repository import IReportSetupRepository
from finhive_app.domain.value_objects.status import ReportList
from finhive_app.infrastructure.database.models import ReportSetupModel
from finhive_app.infrastructure.security.key_provider import active_key_version

_INPUTS = tuple(SetupInputs.__dataclass_fields__)


def _entity(row: ReportSetupModel) -> ReportSetup:
    return ReportSetup(
        id=row.id,
        list_name=ReportList(row.list_name),
        name=row.name,
        inputs=SetupInputs(**{name: getattr(row, name) for name in _INPUTS}),
    )


class SqlAlchemyReportSetupRepository(IReportSetupRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_all(self) -> list[ReportSetup]:
        rows = self._session.query(ReportSetupModel).order_by(ReportSetupModel.id).all()
        return [_entity(row) for row in rows]

    def add(self, list_name: ReportList, name: str, inputs: SetupInputs) -> ReportSetup:
        row = ReportSetupModel(list_name=list_name.value)
        self._write(row, name, inputs)
        self._session.add(row)
        self._session.flush()
        return _entity(row)

    def replace(self, setup_id: int, name: str, inputs: SetupInputs) -> ReportSetup:
        row = self._session.get_one(ReportSetupModel, setup_id)
        self._write(row, name, inputs)
        flag_modified(row, "name")  # written too: the cell is under the key it is stamped with
        self._session.flush()
        return _entity(row)

    def remove(self, setup_id: int) -> bool:
        row = self._session.get(ReportSetupModel, setup_id)
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True

    @staticmethod
    def _write(row: ReportSetupModel, name: str, inputs: SetupInputs) -> None:
        row.name, row.key_version = name, active_key_version()
        for field in _INPUTS:
            setattr(row, field, getattr(inputs, field))
