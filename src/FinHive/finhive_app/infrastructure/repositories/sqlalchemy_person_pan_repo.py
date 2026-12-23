"""`person_pans` and `pan_events` (Alembic 0020). The caller holds the ledger's write lock for every
write, which is what keeps one row per person: the name is ciphertext, so the database cannot."""

from __future__ import annotations

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from finhive_app.application.errors import StaleVersionError
from finhive_app.domain.entities.person_pan import PanAction, PanEvent, PersonPan
from finhive_app.domain.repositories.person_pan_repository import IPersonPanRepository
from finhive_app.infrastructure.database.models import PanEventModel, PersonPanModel
from finhive_app.infrastructure.security.key_provider import active_key_version


def _entity(row: PersonPanModel) -> PersonPan:
    return PersonPan(id=row.id, name=row.name, pan=row.pan, row_version=row.row_version)


class SqlAlchemyPersonPanRepository(IPersonPanRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_all(self) -> list[PersonPan]:
        rows = self._session.query(PersonPanModel).order_by(PersonPanModel.id).all()
        return [_entity(row) for row in rows]

    def get(self, person_id: int) -> PersonPan | None:
        row = self._session.get(PersonPanModel, person_id)
        return None if row is None else _entity(row)

    def add(self, name: str, pan: str) -> PersonPan:
        row = PersonPanModel(name=name, pan=pan, key_version=active_key_version())
        self._session.add(row)
        self._session.flush()
        return _entity(row)

    def change(self, person_id: int, pan: str, expected_version: int) -> PersonPan:
        row = self._at(person_id, expected_version)
        row.pan, row.key_version = pan, active_key_version()
        flag_modified(row, "name")  # written too: both cells are under the key it is stamped with
        self._session.flush()
        return _entity(row)

    def remove(self, person_id: int, expected_version: int) -> None:
        self._session.delete(self._at(person_id, expected_version))
        self._session.flush()

    def _at(self, person_id: int, expected_version: int) -> PersonPanModel:
        row = self._session.get(PersonPanModel, person_id)
        if row is None:
            raise StaleVersionError(0)
        if row.row_version != expected_version:
            raise StaleVersionError(row.row_version)
        return row

    def record(self, event: PanEvent) -> None:
        self._session.add(
            PanEventModel(
                at=event.at,
                person_id=event.person_id,
                action=event.action.value,
                user_id=event.user_id,
                name=event.name,
                key_version=None if event.name is None else active_key_version(),
            )
        )

    def recent_events(self, limit: int) -> list[PanEvent]:
        rows = self._session.query(PanEventModel).order_by(PanEventModel.id.desc()).limit(limit)
        return [
            PanEvent(r.at, r.person_id, PanAction(r.action), r.user_id, r.name) for r in rows
        ]
