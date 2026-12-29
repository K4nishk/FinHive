from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    declared_attr,
    mapped_column,
    relationship,
)

from finhive_app.infrastructure.database.encrypted_types import (
    EncryptedDecimal,
    EncryptedJSON,
    EncryptedRupees,
    EncryptedString,
)

# NPI columns below (identity fields + every financial amount) are encrypted
# at rest (KCH-227, ARB D-15) via the `TypeDecorator`s imported above --
# `finhive/db/encryption.py` AES-256-GCM under the hood. Attribute names are
# UNCHANGED from their plaintext originals (`borrower_name`, not
# `borrower_name_ct`): only the mapped column's type changes, which is what
# keeps every repository and mapping function working without modification.
# `migrations/0003_encrypt_npi_columns.sql` (the Postgres path) uses `_ct`
# suffixes instead; the names converge there, not here.
#
# Each identity column above is paired with a `<column>_bidx` column
# (KCH-229, ADR-2.3/ADR-2.4) -- HMAC-SHA256(key_index, normalize(plaintext))
# [:16], see `finhive/db/blind_index.py` -- which is what equality filters
# run against instead of the `_ct` ciphertext (see
# `sqlalchemy_security_repo.py`). It is computed and kept in sync automatically
# by the mapper events in `blind_index_sync.py`, imported at the bottom of
# this module, never by a repository remembering to set it. Mirrors
# `migrations/0004_add_identity_blind_index.sql` exactly, including which
# columns get one: identity fields only, NEVER an amount -- security amounts
# cluster on round numbers, so a deterministic index over them would be
# reversible by frequency analysis without the key (ADR-2.4).


class Base(DeclarativeBase):
    pass


class SpendBase(DeclarativeBase):
    """The metadata of the per-key spend FILE (Q38), apart from the ledger's own `Base`.

    The ledger and the spend file are different databases. `spend_ledger` belonged to the
    ledger until Alembic 0007 dropped it (wave 3, Q38 debt); it lives on its own base now so
    that `Base.metadata.create_all` (the demo seed, tests, any ledger opened by hand) can
    never make it in a ledger again. Only `spend_store.py` creates it, in the spend file.
    """


class HostedBase(DeclarativeBase):
    """The metadata of tables only a server (Postgres) ledger has (lane KEYDUE, Alembic 0015).

    Like `SpendBase`, apart from the ledger's own `Base`: `Base.metadata.create_all` on a desktop
    SQLite ledger never makes them, so the desktop ledger gains no table. Alembic 0015 makes them
    on Postgres, with row-level security on.
    """


class LedgerRowColumns:
    """The columns of one ledger row. `securities` and `deposits` (Q209) both have exactly these, so
    the encryption, blind indexes, key version and row version of one are those of the other.
    Two tables, not a "kind" column: a report, an Ask tool or an export of the securities can never
    pick up a deposit by forgetting a filter."""

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reference_id: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)
    # borrower_name/depositor_name: index=True removed. A B-tree over
    # AES-GCM ciphertext with a random IV can never serve a lookup -- the
    # same plaintext encrypts to different bytes every time, so there is
    # nothing stable to index. The working replacement is the `_bidx`
    # HMAC blind index below, delivered in this same change (KCH-229 was
    # folded into KCH-227 -- there is no commit where these columns are
    # encrypted and exact-match filtering is broken).
    borrower_name: Mapped[str] = mapped_column(
        "borrower_name_ct", EncryptedString(), nullable=False
    )
    borrower_group: Mapped[str] = mapped_column(
        "borrower_group_ct", EncryptedString(), nullable=False
    )
    depositor_name: Mapped[str] = mapped_column(
        "depositor_name_ct", EncryptedString(), nullable=False
    )
    depositor_group: Mapped[Optional[str]] = mapped_column(
        "depositor_group_ct", EncryptedString(), nullable=True
    )
    # Blind-index companions -- see the module-level comment above. Plain
    # LargeBinary, not one of the encrypted TypeDecorators: an HMAC digest
    # is not further encrypted, it IS the stored value.
    borrower_name_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    borrower_group_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    depositor_name_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    depositor_group_bidx: Mapped[Optional[bytes]] = mapped_column(
        LargeBinary, nullable=True, index=True
    )
    amount: Mapped[int] = mapped_column("amount_ct", EncryptedRupees(), nullable=False)
    giving_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_period: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # Which key_version's master this row's ciphertext is under (KCH-227,
    # ARB D-15). Lets rotation migrate rows incrementally rather than in one
    # big-bang re-encrypt -- see finhive/db/keys.py rotate_field.
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Q43 / KCH-121: raised by 1 on every write (the ORM does it through `version_id_col`; a bulk
    # `Query.update()` goes through `checked_update`, which adds the bump). The API's ETag is
    # `"v<row_version>"`. `server_default` so Alembic 0005's ADD COLUMN backfills 1.
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    @declared_attr.directive
    def __mapper_args__(cls) -> dict:  # noqa: N805 - SQLAlchemy calls it on the class
        return {"version_id_col": cls.row_version}


class SecurityModel(LedgerRowColumns, Base):
    __tablename__ = "securities"


class DepositModel(LedgerRowColumns, Base):
    """The Deposits list (Alembic 0017)."""

    __tablename__ = "deposits"


class SecurityMetaModel(Base):
    __tablename__ = "security_meta"

    year_month: Mapped[str] = mapped_column(String(7), primary_key=True)
    last_order: Mapped[int] = mapped_column(Integer, nullable=False)


class DepositMetaModel(Base):
    """The last reference id number of each month of the Deposits list (as `security_meta`)."""

    __tablename__ = "deposit_meta"

    year_month: Mapped[str] = mapped_column(String(7), primary_key=True)
    last_order: Mapped[int] = mapped_column(Integer, nullable=False)


class SecurityHistoryModel(Base):
    __tablename__ = "security_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reference_id: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    borrower_name: Mapped[str] = mapped_column(
        "borrower_name_ct", EncryptedString(), nullable=False
    )
    borrower_group: Mapped[str] = mapped_column(
        "borrower_group_ct", EncryptedString(), nullable=False
    )
    depositor_name: Mapped[str] = mapped_column(
        "depositor_name_ct", EncryptedString(), nullable=False
    )
    depositor_group: Mapped[Optional[str]] = mapped_column(
        "depositor_group_ct", EncryptedString(), nullable=True
    )
    borrower_name_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    borrower_group_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    depositor_name_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    depositor_group_bidx: Mapped[Optional[bytes]] = mapped_column(
        LargeBinary, nullable=True, index=True
    )
    amount: Mapped[int] = mapped_column("amount_ct", EncryptedRupees(), nullable=False)
    giving_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    paidoff_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    archived_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)


class ReportModel(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[str] = mapped_column(String(20), unique=True, nullable=False, index=True)
    report_mode: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="Pending")
    # Alembic 0019: which list the rows belong to, `securities` or `deposits` (`ReportList`).
    list_name: Mapped[str] = mapped_column(
        String(10), nullable=False, default="securities", server_default="securities"
    )
    # KCH-242: who proposed the report -- "FORM" (a human, via the report
    # form -- every report before this issue) or "AGENT" (Ask FinHive,
    # KCH-243+). `server_default` too, not just `default`, so the migration's
    # `ALTER TABLE ... ADD COLUMN actor ... DEFAULT 'FORM'` backfills every
    # pre-existing row without a second UPDATE pass.
    actor: Mapped[str] = mapped_column(
        String(5), nullable=False, default="FORM", server_default="FORM"
    )
    # The user's own words behind an AGENT-authored report -- NPI (it can
    # name a borrower/amount), encrypted at rest like every other identity
    # column. NULL for a FORM report, which has no such prompt.
    user_request: Mapped[Optional[str]] = mapped_column(
        "user_request_ct", EncryptedString(), nullable=True
    )
    # Correlates an AGENT report back to the conversation turn that proposed
    # it: joins `agent_turns.id`. Deliberately NO FK (KCH-240 decision): the
    # report commits mid-turn, before the turn row exists, and the recorder
    # may drop a row; and `create_all` cannot ALTER an existing table to add
    # one. No index until KCH-253 queries by it.
    turn_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    # ARB D-19 item 21 (lane I): did the owner change any line of an
    # agent-proposed report before deciding on it? False when proposed, True
    # once an edit changed a value. NULL = not tracked: every FORM report, and
    # every AGENT report written before this column existed (unknown, never
    # False). A flag only, no values.
    owner_edited: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    # Alembic 0009 (wave 4): user ids (never a name or an email), NULL until the lane that sets
    # them writes one. `modified_by`/`modified_at`: the last Modify save (W-M). `decided_by`: who
    # approved or declined the report (W-M). Reports decided before 0009 stay NULL.
    modified_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    modified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Alembic 0011 (lane DEL, Q121, Q122): when the report was approved, rejected or reverted, and
    # when it deletes itself. Both UTC, stored without the zone (the repository adds it back).
    # A report that existed at the upgrade has no `decided_at`; its expiry counts from the upgrade.
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # Q43 / KCH-121: raised by 1 on every write (the ORM does it through `version_id_col`; a bulk
    # `Query.update()` goes through `checked_update`, which adds the bump). The API's ETag is
    # `"v<row_version>"`. `server_default` so Alembic 0005's ADD COLUMN backfills 1.
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": row_version}

    # Always in the order the records were made (STACK-FIX 4, PG review S4): Postgres moves an
    # edited row in its heap, so a read with no ORDER BY would list it last after an edit.
    records: Mapped[list[ReportRecordModel]] = relationship(
        "ReportRecordModel",
        back_populates="report",
        cascade="all, delete-orphan",
        order_by="ReportRecordModel.id",
    )


class ReportRecordModel(Base):
    __tablename__ = "report_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("reports.report_id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Nullable since KCH-242: a CREATE-mode row proposes a borrower who has
    # no security yet, so there is no reference_id until ApproveReport mints one
    # on approval (assign_reference_id). Every other mode still always has
    # one -- enforced by the domain entity's __post_init__, not here.
    reference_id: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)
    # borrower_group (KCH-242): CREATE-mode only -- the group a NEW borrower
    # would be filed under, since there is no existing security row to read it
    # from. Deliberately NO `_bidx` companion: this table has never had one
    # for borrower_group (unlike `securities`/`security_history`), and a CREATE
    # proposal's group is not searched by exact match the way an existing
    # security's is.
    borrower_group: Mapped[Optional[str]] = mapped_column(
        "borrower_group_ct", EncryptedString(), nullable=True
    )
    borrower_name: Mapped[str] = mapped_column(
        "borrower_name_ct", EncryptedString(), nullable=False
    )
    depositor_name: Mapped[str] = mapped_column(
        "depositor_name_ct", EncryptedString(), nullable=False
    )
    depositor_group: Mapped[Optional[str]] = mapped_column(
        "depositor_group_ct", EncryptedString(), nullable=True
    )
    # No borrower_group_bidx -- see the borrower_group comment above.
    borrower_name_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    depositor_name_bidx: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, index=True)
    depositor_group_bidx: Mapped[Optional[bytes]] = mapped_column(
        LargeBinary, nullable=True, index=True
    )
    amount: Mapped[int] = mapped_column("amount_ct", EncryptedRupees(), nullable=False)
    # Nullable since KCH-242: a CREATE-mode row has no existing security, so
    # there is no current giving_date -- the proposed one lives in
    # post_extension_giving_date below, per the CREATE row convention.
    giving_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # due_period (KCH-242): CREATE-mode only -- the new security's due_period,
    # carried alongside post_extension_due_date so ApproveReport's CREATE
    # branch can build a SecurityCreateDTO without re-deriving it. Plaintext:
    # it is a term length, not a financial amount (derivation-check note in
    # the KCH-242 plan: a term does not let anyone solve for the principal).
    due_period: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    extension_period: Mapped[int] = mapped_column(Integer, nullable=False)
    extension_period_unit: Mapped[str] = mapped_column(String(10), nullable=False)
    interest_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    commission_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    tds_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # interest_rate/commission_rate stay plaintext (percentages, not
    # balances) -- only the derived amounts below are NPI.
    interest_amount: Mapped[Optional[Decimal]] = mapped_column(
        "interest_amount_ct", EncryptedDecimal(), nullable=True
    )
    commission_amount: Mapped[Optional[Decimal]] = mapped_column(
        "commission_amount_ct", EncryptedDecimal(), nullable=True
    )
    tds_amount: Mapped[Optional[Decimal]] = mapped_column(
        "tds_amount_ct", EncryptedDecimal(), nullable=True
    )
    chq_amount: Mapped[Optional[Decimal]] = mapped_column(
        "chq_amount_ct", EncryptedDecimal(), nullable=True
    )
    post_extension_giving_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    post_extension_due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    paidoff_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Alembic 0010 (wave 4, W-M): what the row said before its FIRST change of period, unit or
    # TDS ("3 months -> 10 days", Q70). NULL until then; set once, never again. Plaintext like
    # `extension_period` itself: a term, a unit and a flag, none of them an amount.
    original_period: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    original_unit: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    original_tds: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    # Alembic 0012 (stack step, Q131): the rate pair the row was made with, so a rate change in
    # Modify (Q113) shows old -> new. Set when the row is written, never changed after; rows that
    # existed at the upgrade got their current pair. Plaintext like the rates themselves.
    original_interest_rate: Mapped[Optional[Decimal]] = mapped_column(Numeric(5, 2), nullable=True)
    original_commission_rate: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(5, 2), nullable=True
    )
    # Q43 / KCH-121: raised by 1 on every write (the ORM does it through `version_id_col`; a bulk
    # `Query.update()` goes through `checked_update`, which adds the bump). The API's ETag is
    # `"v<row_version>"`. `server_default` so Alembic 0005's ADD COLUMN backfills 1.
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": row_version}

    report: Mapped[ReportModel] = relationship("ReportModel", back_populates="records")


class ReportMetaModel(Base):
    __tablename__ = "report_meta"

    report_date: Mapped[str] = mapped_column(String(8), primary_key=True)
    last_order: Mapped[int] = mapped_column(Integer, nullable=False)


class AgentDecisionTallyModel(Base):
    """Alembic 0011 (lane DEL fix cycle, N2): how many decided AGENT reports were deleted (by the
    expiry purge or the owner's Delete), per outcome. The agent's all-time approval rate reads the
    live `reports` rows plus these counts, so a purge never changes it. Written in the delete's own
    transaction. Counts only: no report id, name or amount.

    `outcome`: `approved`, `approved_edited`, `rejected` or `untracked` (owner_edited NULL).
    Left to Alembic 0011 (`ALEMBIC_ONLY_TABLES`), so two starts cannot race to create it."""

    __tablename__ = "agent_decision_tally"

    outcome: Mapped[str] = mapped_column(String(16), primary_key=True)
    reports: Mapped[int] = mapped_column(Integer, nullable=False)


class AgentTurnModel(Base):
    """One Ask FinHive turn (KCH-240). Written only by
    `SqlAlchemyTurnRecorder`.

    Names follow migrations/0005 `agent_turns` where the storage model
    agrees, with these SQLite-path divergences (Postgres 0006 converges
    later): `user_message` is the ENCRYPTED `user_message_ct` (the user's
    typed words are NPI); no `org_id`/`user_id` (single-user app, D-16);
    token/cost/model are nullable (a provider may report no usage). The
    whole trace (events + completions) is ONE encrypted blob: it carries
    ref_ids, dates and possibly model-echoed names. No `_bidx`, no FK.
    `cost_usd` is a canonical Decimal string, never float money.
    """

    __tablename__ = "agent_turns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    user_message: Mapped[str] = mapped_column("user_message_ct", EncryptedString(), nullable=False)
    react_trace: Mapped[dict] = mapped_column("react_trace_ct", EncryptedJSON(), nullable=False)
    prompt_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    feedback: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    step_count: Mapped[int] = mapped_column(Integer, nullable=False)
    finish_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    eval_scores: Mapped[Optional[dict]] = mapped_column(
        "eval_scores_ct", EncryptedJSON(), nullable=True
    )
    # Alembic 0004 (#85): True when some completion of the turn had no cost, so
    # `cost_usd` is the sum of the KNOWN costs only. NULL on a turn recorded
    # before the flag existed (unknown, never False).
    partly_unpriced: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Alembic 0006 (Q40): the optional "What's missing?" text a user gives with a thumbs down.
    # NPI (it is free text), so it is encrypted like `user_message_ct`. NULL until lane W-F's
    # use case writes one; never a plaintext twin.
    feedback_note: Mapped[str | None] = mapped_column(
        "feedback_note_ct", EncryptedString(), nullable=True
    )
    # Alembic 0009 (wave 4): the user id of whoever asked (never a name or an email), for a
    # per-user list of turns. A copy also stays inside the encrypted trace until W-AG moves the
    # AF4 owner check onto this column. NULL on a turn recorded before 0009 (accepted).
    asked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        CheckConstraint("feedback IN ('up','down')", name="agent_turns_feedback_ck"),
        Index("ix_agent_turns_asked_by_created_at", "asked_by", "created_at"),
    )


class SpendLedgerModel(SpendBase):
    """One model call's claim on the monthly spending cap (#85, ARB D-19 item 17).

    Written BEFORE the call is sent (`reserved_usd`, the estimate) and updated
    after it (`settled_usd`, the real cost), under a write lock, so two turns
    in two processes sharing this ledger cannot both spend the same headroom.
    `turn_id` is the id the turn is recorded under in `agent_turns`: a recorded
    turn that has ledger rows is counted from the ledger, never twice.

    NPI rule: ids, a timestamp and two cost strings. No name, amount, text or
    model reply.

    Since wave 3 (Q38) this table lives ONLY in the per-key spend file, made by
    `spend_store.py`. It is on `SpendBase`, not `Base`, so no ledger metadata knows it;
    Alembic 0004 made it in ledgers and Alembic 0007 drops it again.
    """

    __tablename__ = "spend_ledger"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)  # UTC, naive
    reserved_usd: Mapped[str] = mapped_column(String(24), nullable=False)
    settled_usd: Mapped[str | None] = mapped_column(String(24), nullable=True)


class AskUsageModel(HostedBase):
    """One model call, for one person, on a server ledger (lane ASKFIX, Q204, Alembic 0016).

    Written in the SAME transaction as the call's `spend_ledger` reservation (`id` is the
    reservation's id), under the same lock, so the person's daily count and the deployment's total
    cannot disagree. `asked_by` is a user id, never a name or an email. A separate table, not a
    column of `spend_ledger`, because `SpendLedgerModel` is also the DESKTOP's per-key spend file,
    whose existing files have no such column.
    """

    __tablename__ = "ask_usage"
    __table_args__ = (Index("ix_ask_usage_asked_by_created_at", "asked_by", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    asked_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # UTC, naive


class HostedKeyStateModel(HostedBase):
    """The hosted key's rotation date, one row (`id` 1) per server ledger (lane KEYDUE, Q199).

    `rotated_on` is the day the key was last rotated (`tools.rotate_server_key`), or the first
    hosted start when it never was; the due date is one year later (H-Q31). `rotated_key_version`
    is the key version that rotation moved the ledger to. `reminders_due_on` and `reminders_sent`
    record which email reminders went for that due date (each once). `reminder_addresses` holds
    the owner's list of addresses (at most 5) as one encrypted JSON value: personal data, so
    `_ct`, which key rotation re-encrypts with every other encrypted column. `key_version` is the
    key that value is under.

    NPI rule: dates, version numbers and stage names in clear; the addresses encrypted. No name,
    group or amount.
    """

    __tablename__ = "hosted_key_state"
    __table_args__ = (CheckConstraint("id = 1", name="hosted_key_state_one_row_ck"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    rotated_on: Mapped[date] = mapped_column(Date, nullable=False)
    rotated_key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    reminders_due_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    reminders_sent: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reminder_addresses: Mapped[Optional[list]] = mapped_column(
        "reminder_addresses_ct", EncryptedJSON(), nullable=True
    )
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class PersonPanModel(Base):
    """One person's PAN (Alembic 0020; Q215 to Q217, Q221). Name and PAN are both ciphertext. No
    blind index beside either: a PAN has so few forms that an index over it could be worked
    backwards, and the people are few enough to open and compare."""

    __tablename__ = "person_pans"
    # A person's number is never given out again: `pan_events` points at it.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column("name_ct", EncryptedString(), nullable=False)
    pan: Mapped[str] = mapped_column("pan_ct", EncryptedString(), nullable=False)
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": row_version}


class PanEventModel(Base):
    """The record of every PAN added, changed, revealed or removed (Q217). Never the PAN. The name
    is ciphertext (Alembic 0021, Q227), empty on a record written before it. Rows are only ever
    added."""

    __tablename__ = "pan_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # UTC, naive
    person_id: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str | None] = mapped_column("name_ct", EncryptedString(), nullable=True)
    key_version: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)


class ReportSetupModel(Base):
    """The inputs of a report under a name (Alembic 0023, Q239). The name is free text, so it may
    hold a client's name: ciphertext. The rest is a mode, rates and a period."""

    __tablename__ = "report_setups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    list_name: Mapped[str] = mapped_column(String(10), nullable=False)
    name: Mapped[str] = mapped_column("name_ct", EncryptedString(), nullable=False)
    mode: Mapped[str] = mapped_column(String(10), nullable=False)
    interest_rate: Mapped[str] = mapped_column(String(8), nullable=False)
    commission_rate: Mapped[str] = mapped_column(String(8), nullable=False)
    commission_per: Mapped[str] = mapped_column(String(5), nullable=False)
    period: Mapped[int] = mapped_column(Integer, nullable=False)
    unit: Mapped[str] = mapped_column(String(6), nullable=False)
    tds: Mapped[bool] = mapped_column(Boolean, nullable=False)
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)


class SecurityEventModel(Base):
    """The owner's security record (Alembic 0024, Q246): a time, one word and a user id. No name,
    no email and no value, so there is no encrypted column. The newest 2,000 are kept."""

    __tablename__ = "security_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # UTC, naive
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AppSecretModel(Base):
    """FinHive's own secrets, encrypted (Alembic 0024, Q247): the AI service's key."""

    __tablename__ = "app_secrets"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column("value_ct", EncryptedString(), nullable=False)
    key_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)


class UserPreferencesModel(Base):
    """One person's display preferences (wave 3, lane W-P; Alembic 0008). The row is the
    person's own: `user_id` is the key, and the API only ever reads or writes the caller's row.

    NPI rule: a theme name and a map of status to colour. No name, group or amount, so there
    is deliberately no encrypted column.
    """

    __tablename__ = "user_preferences"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    theme: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status_colours: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    value_size: Mapped[str | None] = mapped_column(String(8), nullable=True)  # Alembic 0024
    heading_size: Mapped[str | None] = mapped_column(String(8), nullable=True)

    __mapper_args__ = {"version_id_col": row_version}


class MetricsEventModel(Base):
    """One operational event (ARB D-19 items 19-20, lane I): a use-case call, an
    agent turn, or one model call inside a turn. Kept 90 days, then folded into
    `metrics_daily`.

    NPI rule: names of use cases and models, durations, outcome and exception
    TYPE names, and counts only. Never a borrower name, group, amount, a message
    or any free text, so there is deliberately no encrypted column here.
    `cost_usd` is the LLM bill (a canonical Decimal string), not a security amount.
    """

    __tablename__ = "metrics_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)  # UTC, naive
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # use_case | agent_turn | model_call
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    error_type: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    steps: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    model_calls: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    unpriced_calls: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class MetricsDailyModel(Base):
    """Daily totals per (day, kind, name, outcome), kept indefinitely. Written
    by retention when it folds raw events older than 90 days. Same NPI rule as
    `metrics_events`."""

    __tablename__ = "metrics_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    outcome: Mapped[str] = mapped_column(String(32), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, nullable=False)
    total_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    max_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[str] = mapped_column(String(24), nullable=False, default="0")


# Registers the before_insert/before_update mapper events that keep every
# `_bidx` column above in sync with its identity column automatically
# (KCH-229). Imported here, after the classes it targets exist, so that the
# mere act of importing `models` -- which every repository already does --
# is what wires the hooks up; no repository or caller has to remember to.
from finhive_app.infrastructure.database import blind_index_sync  # noqa: E402,F401
