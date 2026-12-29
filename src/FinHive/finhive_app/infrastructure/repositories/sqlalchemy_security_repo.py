from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import case
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from finhive.db.blind_index import compute_blind_index
from finhive.db.encryption import DecryptionError
from finhive_app.application.errors import StaleVersionError
from finhive_app.domain.entities.security import Security
from finhive_app.domain.errors import DataUnreadableError
from finhive_app.domain.repositories.security_repository import (
    DuplicateReferenceIdError,
    ISecurityRepository,
    SecurityNotFoundError,
)
from finhive_app.domain.value_objects.money import Money
from finhive_app.domain.value_objects.reference_id import ReferenceId
from finhive_app.domain.value_objects.status import SecurityStatus
from finhive_app.infrastructure.database.blind_index_sync import checked_update
from finhive_app.infrastructure.database.models import SecurityModel
from finhive_app.infrastructure.database.versioning import (
    ROW_GONE,
    compare_and_delete,
    compare_and_swap,
)
from finhive_app.infrastructure.security.key_provider import candidate_key_index

# Two bound parameters per security (the WHEN and the THEN) plus one for IN: 300 securities stay far
# below SQLite's 999-parameter floor.
_BULK_STATUS_CHUNK = 300


def security_model_to_entity(model: SecurityModel) -> Security:
    """Map ORM model to domain entity."""
    return Security(
        id=model.id,
        reference_id=ReferenceId(model.reference_id),
        borrower_name=model.borrower_name,
        borrower_group=model.borrower_group,
        depositor_name=model.depositor_name,
        depositor_group=model.depositor_group,
        amount=Money(model.amount),
        giving_date=model.giving_date,
        due_period=model.due_period,
        due_date=model.due_date,
        status=SecurityStatus(model.status),
        is_active=model.is_active,
        created_at=model.created_at,
        updated_at=model.updated_at,
        row_version=model.row_version,
    )


def security_entity_to_model(
    security: Security, model_class: type = SecurityModel
) -> SecurityModel:
    """Map domain entity to ORM model (`SecurityModel`, or `DepositModel` for a deposit)."""
    model = model_class(
        reference_id=str(security.reference_id),
        borrower_name=security.borrower_name,
        borrower_group=security.borrower_group,
        depositor_name=security.depositor_name,
        depositor_group=security.depositor_group,
        amount=int(security.amount),
        giving_date=security.giving_date,
        due_period=security.due_period,
        due_date=security.due_date,
        status=security.status.value,
        is_active=security.is_active,
        created_at=security.created_at,
        updated_at=security.updated_at,
    )
    if security.id is not None:
        model.id = security.id
    return model


class SqlAlchemySecurityRepository(ISecurityRepository):
    def __init__(self, session: Session, model: type = SecurityModel) -> None:
        """`model` is the list this repository reads and writes: the securities, or the deposits
        (`DepositModel`, the same columns). One repository never sees both."""
        self._session = session
        self._model = model

    def get_by_reference_id(self, ref_id: str) -> Optional[Security]:
        if "\x00" in ref_id:
            return None  # PostgreSQL text cannot hold it: the query fails there (a 500)
        model = (
            self._session.query(self._model)
            .filter(self._model.reference_id == ref_id)
            .first()
        )
        if model is None:
            return None
        return security_model_to_entity(model)

    def get_all_active(self, filters: Optional[dict] = None) -> list[Security]:
        """`borrower_group`/`borrower_name`/`depositor_name`/`depositor_group`
        filter on the `_bidx` blind-index columns, not the `_ct` ciphertext
        (KCH-229) -- equality only, computed with the same
        `compute_blind_index` the write path uses, so a filter value matches
        iff `normalize(value)` equals `normalize()` of some stored plaintext.

        This is a deliberate behaviour change from the pre-encryption
        `ilike(f"%{value}%")` substring match: `ilike('%bg1%')` also matched
        `bg13`, an over-match bug (see
        tests/integration/test_filter_logic.py::test_borrower_group_bg1_does_not_match_bg13).
        Substring/fuzzy matching moves to `EntityResolver` in the
        application layer (KCH-236), not reproduced here.
        """
        query = self._session.query(self._model).filter(self._model.is_active == True)  # noqa: E712

        if filters:
            key_indexes = candidate_key_index()
            if filters.get("borrower_group"):
                query = query.filter(
                    self._model.borrower_group_bidx.in_(
                        [
                            compute_blind_index(
                                filters["borrower_group"], k, column="borrower_group"
                            )
                            for k in key_indexes
                        ]
                    )
                )
            if filters.get("borrower_name"):
                query = query.filter(
                    self._model.borrower_name_bidx.in_(
                        [
                            compute_blind_index(filters["borrower_name"], k, column="borrower_name")
                            for k in key_indexes
                        ]
                    )
                )
            if filters.get("depositor_name"):
                query = query.filter(
                    self._model.depositor_name_bidx.in_(
                        [
                            compute_blind_index(
                                filters["depositor_name"], k, column="depositor_name"
                            )
                            for k in key_indexes
                        ]
                    )
                )
            if filters.get("depositor_group"):
                query = query.filter(
                    self._model.depositor_group_bidx.in_(
                        [
                            compute_blind_index(
                                filters["depositor_group"], k, column="depositor_group"
                            )
                            for k in key_indexes
                        ]
                    )
                )
            # by_months is NOT applied at DB level — it's an
            # application-layer filter

        models = query.all()
        return [security_model_to_entity(m) for m in models]

    def get_all_active_for_update(self) -> list[Security]:
        """`SELECT ... FOR UPDATE` on PostgreSQL; SQLite has no row locks and drops the clause
        (its caller holds the ledger's write lock). `populate_existing` so a row this session
        already holds is read again."""
        query = self._session.query(self._model).filter(self._model.is_active == True)  # noqa: E712
        models = query.with_for_update().populate_existing().all()
        return [security_model_to_entity(m) for m in models]

    def add(self, security: Security) -> Security:
        """Insert a new security. Never updates an existing row."""
        if security.id is not None:
            raise ValueError("add() takes a security that has no id yet; use update()")
        ref_id_str = str(security.reference_id)
        model = security_entity_to_model(security, self._model)
        # A SAVEPOINT, so a lost race undoes this INSERT only and the
        # rows already staged in the unit of work survive. On SQLite this
        # is only safe because the engine begins its own transactions:
        # see session.configure_sqlite_transactions.
        #
        # There is no lookup first: the unique reference_id decides, so a
        # security another writer committed between the caller's read and this
        # INSERT is reported as a clash, never overwritten.
        # Flush other pending rows first, so a failure there is never
        # mistaken for this INSERT's clash.
        self._session.flush()
        try:
            with self._session.begin_nested():
                self._session.add(model)
                self._session.flush()
        except IntegrityError as exc:
            if not self._is_reference_id_clash(exc, self._model.__tablename__):
                raise
            raise DuplicateReferenceIdError(ref_id_str) from None
        return security_model_to_entity(model)

    def update(self, security: Security, expected_version: int | None = None) -> Security:
        """Update the security whose database id is `security.id`. The reference id
        is the security's name, not a field to change, so it is left as stored.

        `expected_version` (Q43): when given, the write lands only if the stored
        `row_version` equals it, else `StaleVersionError` carries the current one."""
        # Both columns: SQLite reuses the id of a deleted security, so the id
        # alone could name a different security by the time this runs.
        model = None
        if security.id is not None:
            model = (
                self._session.query(self._model)
                .filter(
                    self._model.id == security.id,
                    self._model.reference_id == str(security.reference_id),
                )
                .first()
            )
        if model is None:
            if expected_version is not None:
                raise StaleVersionError(ROW_GONE)  # deleted after the caller read it
            raise SecurityNotFoundError(security.id)
        return self._write_fields(model, security, expected_version)

    def replace(
        self, reference_id: str, security: Security, expected_version: int | None = None
    ) -> Security:
        """Overwrite the security that holds `reference_id` (the import's
        owner-approved overwrite)."""
        model = (
            self._session.query(self._model)
            .filter(self._model.reference_id == reference_id)
            .first()
        )
        if model is None or (security.id is not None and security.id != model.id):
            if model is None and expected_version is not None:
                raise StaleVersionError(ROW_GONE)
            raise SecurityNotFoundError(reference_id)
        return self._write_fields(model, security, expected_version)

    def _write_fields(
        self, model: SecurityModel, security: Security, expected_version: int | None = None
    ) -> Security:
        def apply() -> None:
            model.borrower_name = security.borrower_name
            model.borrower_group = security.borrower_group
            model.depositor_name = security.depositor_name
            model.depositor_group = security.depositor_group
            model.amount = int(security.amount)
            model.giving_date = security.giving_date
            model.due_period = security.due_period
            model.due_date = security.due_date
            model.status = security.status.value
            model.is_active = security.is_active
            model.updated_at = security.updated_at

        if expected_version is not None:
            compare_and_swap(self._session, model, expected_version, apply)
            return security_model_to_entity(model)
        apply()
        try:
            self._session.flush()
        except StaleDataError:
            # Another writer committed to this row between our read and our UPDATE
            # (`version_id_col` refused it). The caller named no version, so this is the
            # old "changed or removed by someone else" case, not a conflict to report.
            raise SecurityNotFoundError(security.id) from None
        return security_model_to_entity(model)

    @staticmethod
    def _is_reference_id_clash(exc: IntegrityError, table: str = "securities") -> bool:
        """True only for a UNIQUE violation on this list's `reference_id`.

        The driver's error code decides the kind (a NOT NULL error that names
        the column is not a clash); the text only names the column. Nothing
        here is shown to anyone.
        """
        orig = exc.orig
        text = str(orig).lower()
        # PostgreSQL (asyncpg: sqlstate, psycopg2: pgcode): 23505 = unique_violation.
        state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if isinstance(state, str) and not state.startswith("SQLITE"):
            if state != "23505":
                return False
            diag = getattr(orig, "diag", None)
            constraint = (
                getattr(diag, "constraint_name", None)
                or getattr(orig, "constraint_name", None)
                or ""
            )
            # The model's unique index, and the hosted schema's UNIQUE (org_id, reference_id).
            names = {f"ix_{table}_reference_id", f"{table}_org_id_reference_id_key"}
            return constraint in names or "reference_id" in text
        # SQLite: "UNIQUE constraint failed: securities.reference_id" (or a column list).
        name = getattr(orig, "sqlite_errorname", None)
        if name is not None:
            unique = name == "SQLITE_CONSTRAINT_UNIQUE"
        else:  # Python < 3.11 has no error name; the message starts the same way
            unique = text.startswith("unique constraint failed")
        columns = [c.strip() for c in text.partition(":")[2].split(",")]
        return unique and f"{table}.reference_id" in columns

    def delete(self, reference_id: str, expected_version: int | None = None) -> None:
        """Delete the security. With `expected_version` (Q43) the delete lands only if the stored
        `row_version` equals it, else `StaleVersionError` carries the stored one (0 when the
        security is already gone)."""
        model = (
            self._session.query(self._model)
            .filter(self._model.reference_id == reference_id)
            .first()
        )
        if model is None:
            if expected_version is not None:
                raise StaleVersionError(ROW_GONE)
            return
        if expected_version is not None:
            compare_and_delete(self._session, model, expected_version)
            return
        self._session.delete(model)
        self._session.flush()

    def bulk_update_status(self, updates: list[tuple[str, SecurityStatus]]) -> None:
        """Set many securities' statuses in ONE UPDATE (R10.3): `SET status = CASE reference_id
        WHEN ? THEN ? ... END WHERE reference_id IN (...)`, not one statement per security.

        A very long list is cut into chunks of `_BULK_STATUS_CHUNK` so no statement passes
        SQLite's bound-parameter limit; each chunk is still one statement. A reference named
        twice keeps the last status (what the old one-by-one loop did)."""
        wanted = {str(ref_id): status.value for ref_id, status in updates}
        refs = list(wanted)
        for start in range(0, len(refs), _BULK_STATUS_CHUNK):
            chunk = refs[start : start + _BULK_STATUS_CHUNK]
            checked_update(
                self._session.query(self._model).filter(self._model.reference_id.in_(chunk)),
                {
                    "status": case(
                        {ref: wanted[ref] for ref in chunk},
                        value=self._model.reference_id,
                    ),
                    "updated_at": datetime.now(),
                },
                synchronize_session="fetch",
            )
        self._session.flush()

    def bulk_update_dates(self, updates: list[dict]) -> None:
        """Bulk update giving_date and due_date for securities.

        updates: list of {reference_id, giving_date, due_date}
        """
        for update in updates:
            checked_update(
                self._session.query(self._model).filter(
                    self._model.reference_id == update["reference_id"]
                ),
                {
                    "giving_date": update["giving_date"],
                    "due_date": update["due_date"],
                    "updated_at": datetime.now(),
                },
                synchronize_session="fetch",
            )
        self._session.flush()

    def set_inactive(self, reference_id: str) -> None:
        checked_update(
            self._session.query(self._model).filter(self._model.reference_id == reference_id),
            {
                "is_active": False,
                "status": SecurityStatus.PAIDOFF.value,
                "updated_at": datetime.now(),
            },
            synchronize_session="fetch",
        )
        self._session.flush()

    def set_active(self, reference_id: str, status: SecurityStatus) -> None:
        """Bring an archived row back (the undo of a deposit's paid off)."""
        checked_update(
            self._session.query(self._model).filter(self._model.reference_id == reference_id),
            {"is_active": True, "status": status.value, "updated_at": datetime.now()},
            synchronize_session="fetch",
        )
        self._session.flush()

    def match_keys(self, active_only: bool = True) -> dict[str, tuple]:
        m = self._model
        query = self._session.query(
            m.reference_id,
            m.borrower_name_bidx,
            m.depositor_name_bidx,
            m.giving_date,
            m.due_date,
        )
        if active_only:
            query = query.filter(m.is_active == True)  # noqa: E712
        return {r[0]: (bytes(r[1]), bytes(r[2]), r[3], r[4]) for r in query.all()}

    def candidate_match_keys(
        self, borrower_name: str, depositor_name: str, giving_date: date, due_date: date | None
    ) -> list[tuple]:
        return [
            (
                compute_blind_index(borrower_name, k, column="borrower_name"),
                compute_blind_index(depositor_name, k, column="depositor_name"),
                giving_date,
                due_date,
            )
            for k in candidate_key_index()
        ]

    def amounts_of(self, reference_ids: list[str]) -> dict[str, int]:
        m = self._model
        found: dict[str, int] = {}
        try:
            for start in range(0, len(reference_ids), _BULK_STATUS_CHUNK):
                chunk = reference_ids[start : start + _BULK_STATUS_CHUNK]
                query = self._session.query(m.reference_id, m.amount).filter(
                    m.reference_id.in_(chunk)
                )
                found.update({ref: int(amount) for ref, amount in query.all()})
        except DecryptionError as exc:
            raise DataUnreadableError("while comparing amounts") from exc
        return found

    def get_unique_values(self, field: str, active_only: bool = True) -> list[str]:
        """Distinct values of an identity/plaintext column.

        Pre-encryption this ran `SELECT DISTINCT <column>` at the DB level.
        That no longer works for an encrypted column (KCH-229): `_ct` is
        random-IV ciphertext, so `DISTINCT` dedupes nothing -- every row's
        ciphertext for the same plaintext differs, and there is no
        `_bidx`-based shortcut for "distinct" the way there is for equality.
        Loading the rows through the ORM (which transparently decrypts) and
        deduping in Python is correct for any column, encrypted or not.

        Operator-accepted full-table decrypt at current single-user scale
        (~20 securities, microseconds) -- no caching or optimisation added. At a
        larger scale the pattern is columnar storage with selective column
        decryption; that is tracked separately and not built here.
        """
        # Mapped columns only. `hasattr` alone would accept `metadata`,
        # `registry` or any method and then try to sort whatever came back.
        if field not in self._model.__mapper__.columns.keys():
            return []

        query = self._session.query(self._model)
        if active_only:
            query = query.filter(self._model.is_active == True)  # noqa: E712

        try:
            values = {getattr(model, field) for model in query.all()}
        except DecryptionError as exc:
            # Translate at the layer that owns the storage concern. The
            # presentation layer must not import finhive to know what
            # happened, and it must not be handed an empty list -- an
            # unreadable ledger and an empty one are different facts.
            raise DataUnreadableError(
                f"while reading distinct values of {field!r}"
            ) from exc
        values.discard(None)
        return sorted(values)

    def get_value_group_pairs(
        self, field: str, group_field: str | None, active_only: bool = True
    ) -> list[tuple[str, str | None]]:
        """Like `get_unique_values`, with each value's group read from the same rows: one
        query. Mapped columns only."""
        columns = self._model.__mapper__.columns
        if field not in columns or (group_field is not None and group_field not in columns):
            return []
        query = self._session.query(self._model)
        if active_only:
            query = query.filter(self._model.is_active == True)  # noqa: E712
        try:
            pairs = {
                (getattr(m, field), getattr(m, group_field) if group_field else None)
                for m in query.all()
            }
        except DecryptionError as exc:
            raise DataUnreadableError(f"while reading distinct values of {field!r}") from exc
        return sorted(
            ((v, g) for v, g in pairs if v is not None), key=lambda p: (p[0], p[1] or "")
        )
