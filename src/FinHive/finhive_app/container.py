"""
ApplicationServiceLocator -- wires dependencies together.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING

from finhive_app.application.agent.llm_port import LLMPort
from finhive_app.application.agent.tools.propose_tools import build_propose_registry
from finhive_app.application.agent.tools.read_tools import build_read_registry
from finhive_app.application.deposit_list import deposit_uow
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock, SystemClock
from finhive_app.application.interfaces.spreadsheet import SpreadsheetReader
from finhive_app.application.interfaces.turn_feedback import TurnFeedbackStore
from finhive_app.application.interfaces.turn_recorder import TurnRecorder
from finhive_app.application.use_cases.agent.record_answer_feedback import (
    RecordAnswerFeedback,
)
from finhive_app.application.use_cases.agent.run_agent_turn import RunAgentTurn
from finhive_app.application.use_cases.agent.start_agent_conversation import (
    StartAgentConversation,
)
from finhive_app.application.use_cases.data.import_securities import ImportSecurities
from finhive_app.application.use_cases.reports.get_reports import GetPendingReports
from finhive_app.application.use_cases.securities.build_entity_resolver import (
    BuildEntityResolver,
)
from finhive_app.application.use_cases.securities.get_autocomplete import (
    GetAutocompleteValues,
)
from finhive_app.application.use_cases.securities.get_protected_names import (
    GetProtectedNames,
)
from finhive_app.infrastructure.csv.import_service import CsvImportService
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from finhive_app.infrastructure.recovery.backup_service import BackupService
from finhive_app.infrastructure.recovery.recovery_service import RecoveryService
from finhive_app.infrastructure.repositories.sqlalchemy_turn_feedback_store import (
    SqlAlchemyTurnFeedbackStore,
)
from finhive_app.infrastructure.repositories.sqlalchemy_turn_recorder import (
    SqlAlchemyTurnRecorder,
)
from finhive_app.infrastructure.security.key_move import BackupProof
from finhive_app.infrastructure.security.key_provider import (
    load_or_create_keys,
    set_active_key_ring,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Sequence
    from pathlib import Path

    from finhive.db.keys import KeyRing
    from finhive_app.infrastructure.security.key_move import Moved


class LedgerBackupError(RuntimeError):
    """The copy taken before a ledger upgrade failed, so the upgrade did not run."""

    def __init__(self) -> None:
        super().__init__("the ledger could not be backed up before its upgrade")


def _is_the_configured_ledger(engine) -> bool:
    """True when `engine` is open on the server database `FINHIVE_DATABASE_URL` names."""
    from finhive_app.infrastructure.database.database_url import (
        DatabaseUrlError,
        is_sqlite,
        resolve_database_url,
    )

    try:
        url = resolve_database_url()
    except DatabaseUrlError:
        return False
    return not is_sqlite(url) and engine.url == url


class Container:
    def __init__(self) -> None:
        self.recovery_service = RecoveryService()
        self.backup_service = BackupService()
        self.event_bus = EventBus()
        self.clock: Clock = SystemClock()
        self.turn_recorder: TurnRecorder = SqlAlchemyTurnRecorder(DatabaseSession.get_session)
        self._key_ring: KeyRing | None = None
        # One change of the key at a time in this process: a rotation and a move would each
        # work from a copy the other is replacing (lane KEY).
        self.key_lock = threading.Lock()
        self.backup_proof = BackupProof()

    def get_spreadsheet_reader(self) -> SpreadsheetReader:
        return CsvImportService()

    def get_import_securities(self) -> ImportSecurities:
        return ImportSecurities(self.get_uow, self.get_spreadsheet_reader(), self.clock)

    def get_uow(self) -> SqlAlchemyUnitOfWork:
        session = DatabaseSession.get_session()
        return SqlAlchemyUnitOfWork(session)

    def get_key_ring(
        self,
        also_protect: Sequence[Path] = (),
        *,
        server_ledger: bool = True,
        env_key_only: bool = False,
    ) -> KeyRing:
        """The master key ring, loaded once per process.

        Lazy rather than loaded in `__init__` so constructing a Container in a
        test that never touches encryption does not require a configured key.
        Callers that write NPI must go through here -- repositories never read
        the environment themselves.

        With no key configured, a key file is created on first use (F-006)
        unless `DB_PATH` -- or a database in `also_protect`, e.g. the demo
        seeder's target -- already holds encrypted data.

        `server_ledger=False` says this call is about database FILES only, whatever the
        environment names (the demo seeder's `--db`): the open engine is not consulted.
        `env_key_only=True` (the seeder run against a server ledger) never makes or reads a key
        file. Hosted mode implies it.
        """
        if self._key_ring is None:
            from finhive_app import config

            # A server ledger (FINHIVE_DATABASE_URL, Postgres) has no file: its key is checked
            # against the rows through the open engine (hosted mode and `env_key_only` take the
            # key from the environment alone).
            engine = DatabaseSession.get_engine() if server_ledger else None
            if engine is not None and not _is_the_configured_ledger(engine):
                engine = None  # one left over from another database: not the one to check
            self._key_ring = load_or_create_keys(
                db_paths=[config.DB_PATH, *also_protect],
                engine=engine,
                server=env_key_only,
            )
            # Wires up the encrypted-column TypeDecorators (KCH-227) -- they
            # cannot reach this Container, so this is the one call site that
            # makes the just-loaded ring the active key they read.
            set_active_key_ring(self._key_ring)
        return self._key_ring

    def get_run_agent_turn(
        self, llm: LLMPort | None = None, *, person_daily_call_cap: int | None = None
    ) -> RunAgentTurn:
        """The Ask FinHive turn graph. `llm` is injectable (tests pass a
        `RecordedFakeLLM`, or a router); by default it is the model router
        built from `data/settings.json`: GPT-6 Luna first, GPT-6.1 Sol as the
        step-up, a disabled home-box route, the masking gate before every
        route and the monthly spending cap (ARB D-18). Construction opens no
        connection -- the first `complete()` call does -- but a missing API
        key raises `LLMConfigError` here, at construction. `person_daily_call_cap` (hosted Ask
        FinHive only, Q204) also counts every call for the person who asked."""
        from finhive_app import config

        if llm is None:
            from finhive_app.infrastructure.llm.router_factory import build_router
            from finhive_app.infrastructure.llm.settings import (
                load_llm_settings,
                load_router_settings,
            )

            llm = build_router(
                load_router_settings(),
                load_llm_settings(),
                self.get_spend_meter(),
                client_factory=self._cloud_client,
                # looked up only at a cap hit, so building the router starts no metrics writer
                on_cap_hit=lambda name: self.metrics_store().record_cap_hit(name),
            )
        uow_factory = self.get_uow

        def propose_registry_for(
            *, user_request: str, turn_id: str, question_tokenised: str | None = None
        ):
            return build_propose_registry(
                uow_factory,
                self.clock,
                self.event_bus,
                user_request=user_request,
                turn_id=turn_id,
                question_tokenised=question_tokenised,
            )

        return RunAgentTurn(
            llm,
            build_read_registry(uow_factory, self.clock),
            propose_registry_for,
            recorder=self.turn_recorder,
            # hosted mode: a turn ends by itself before the request's time limit (C2 S2)
            time_budget_s=config.agent_turn_budget_seconds(),
            person_daily_call_cap=person_daily_call_cap,
        )

    def turn_feedback_store(self) -> TurnFeedbackStore:
        """Where a thumbs and its note are kept: the ledger's `agent_turns` row (Q40)."""
        return SqlAlchemyTurnFeedbackStore(DatabaseSession.get_session)

    def get_record_answer_feedback(self) -> RecordAnswerFeedback:
        return RecordAnswerFeedback(self.turn_feedback_store())

    def get_start_agent_conversation(self) -> StartAgentConversation:
        uow_factory = self.get_uow
        get_autocomplete = GetAutocompleteValues(uow_factory)
        return StartAgentConversation(
            BuildEntityResolver(get_autocomplete),
            GetProtectedNames(
                get_autocomplete,
                GetPendingReports(uow_factory),
                GetAutocompleteValues(deposit_uow(uow_factory)),
            ),
            new_id=lambda: uuid.uuid4().hex,
        )

    # --- identity (lane E, ARB D-19 item 7) ---------------------------------

    def identity_provider(self):
        """The sign-in provider `auth.provider` in settings.json selects (default
        "local"); in hosted mode `FINHIVE_AUTH_PROVIDER` wins. Built once per Container."""
        provider = getattr(self, "_identity_provider_instance", None)
        if provider is None:
            from finhive_app import config
            from finhive_app.infrastructure.auth.accounts_home import accounts_data_dir
            from finhive_app.infrastructure.auth.settings import (
                build_identity_provider,
                resolve_auth_settings,
            )

            settings = resolve_auth_settings(config.SETTINGS_FILE)
            sessions = None
            data_dir = config.DATA_DIR
            if settings.provider == "local":
                # The local provider keeps refresh tokens in the ledger.
                from finhive_app.infrastructure.alembic_migrations import upgrade_to_head

                upgrade_to_head(DatabaseSession.get_engine())
                sessions = DatabaseSession.get_session
                data_dir = accounts_data_dir(sessions)  # a demo ledger has its own (Q208)
            provider = build_identity_provider(
                settings, data_dir, session_factory=sessions, derive_key=self._sign_in_key
            )
            self._identity_provider_instance = provider
        return provider

    def _sign_in_key(self, salt: bytes) -> bytes:
        """Q241: the key that signs sign-in tokens, from the master key and the stored salt. The
        ACTIVE ring, which a rotation replaces."""
        from finhive_app.infrastructure.security.key_provider import active_sign_in_key

        self._need_an_open_key()
        return active_sign_in_key(salt)

    def _need_an_open_key(self) -> None:
        """Loads the key if none is open. Raises while it is locked or away."""
        from finhive_app.infrastructure.security.key_provider import has_active_key_ring

        if not has_active_key_ring():
            self.get_key_ring()

    def password_service(self):
        """Passwords and accounts at the outside sign-in service (Q230), or None for local
        sign-in. Built once per Container."""
        if not hasattr(self, "_password_service_instance"):
            from finhive_app import config
            from finhive_app.infrastructure.auth.settings import (
                build_password_service,
                resolve_auth_settings,
            )

            self._password_service_instance = build_password_service(
                resolve_auth_settings(config.SETTINGS_FILE)
            )
        return self._password_service_instance

    def memberships(self):
        """The `memberships` repository. Makes sure the Alembic migration has run."""
        repo = getattr(self, "_memberships_instance", None)
        if repo is None:
            from finhive_app.infrastructure.alembic_migrations import upgrade_to_head
            from finhive_app.infrastructure.auth.membership_repo import (
                SqlAlchemyMembershipRepository,
            )

            upgrade_to_head(DatabaseSession.get_engine())
            repo = SqlAlchemyMembershipRepository(DatabaseSession.get_session)
            self._memberships_instance = repo
        return repo

    def preferences_store(self):
        """The `user_preferences` store (wave 3, lane W-P). The ledger table comes from
        `create_all` or Alembic 0008, which start-up has already run."""
        from finhive_app.infrastructure.repositories.sqlalchemy_preferences_repo import (
            SqlAlchemyPreferencesStore,
        )

        return SqlAlchemyPreferencesStore(DatabaseSession.get_session)

    def get_spend_meter(self):
        """The spend meter: both caps count in ONE file per API key, outside every ledger
        (Q38, `infrastructure/llm/spend_store.py`), so every process that uses the key shares
        one count. Built once per Container; it opens nothing until a key is set and used.
        On a server database (Postgres, the hosted service) the count lives in the database
        instead, so a restart does not reset the daily cap (T5)."""
        meter = getattr(self, "_spend_meter_instance", None)
        if meter is None:
            from finhive_app.application.agent.llm_port import LLMConfigError
            from finhive_app.infrastructure.llm.settings import (
                RouterSettings,
                default_routes,
                load_router_settings,
            )
            from finhive_app.infrastructure.llm.spend_store import spend_meter_for

            try:
                settings = load_router_settings()
            except LLMConfigError:  # no settings file yet: the default route and key apply
                settings = RouterSettings(routes=default_routes())
            # A server database counts in the database (T5); SQLite keeps the spend file.
            meter = spend_meter_for(
                settings, DatabaseSession.get_engine(), environ=self._ask_environ()
            )
            self._spend_meter_instance = meter
        return meter

    # --- the security record and FinHive's own secrets (Q246, Q247) ----------

    def security_log(self):
        from finhive_app.infrastructure.security.security_log import SecurityLog

        return SecurityLog(DatabaseSession.get_session)

    def app_secrets(self):
        from finhive_app.infrastructure.security.app_secrets import AppSecrets

        self._need_an_open_key()  # it encrypts them
        return AppSecrets(DatabaseSession.get_session)

    def ask_key_name(self) -> str:
        """The name of the AI service's key: every cloud route uses the same one."""
        from finhive_app.application.agent.llm_port import LLMConfigError
        from finhive_app.infrastructure.llm.settings import (
            DEFAULT_KEY_ENV,
            cloud_key_env,
            load_router_settings,
        )

        try:
            return cloud_key_env(load_router_settings()) or DEFAULT_KEY_ENV
        except LLMConfigError:
            return DEFAULT_KEY_ENV

    def _ask_environ(self):
        """Where Ask FinHive's key is read: FinHive's own store, then the environment. A hosted
        service has only the environment (its secret store fills it)."""
        import os

        from finhive_app import config
        from finhive_app.infrastructure.security.app_secrets import SecretsFirst

        if config.hosted_mode():
            return os.environ
        return SecretsFirst(self.app_secrets(), frozenset({self.ask_key_name()}))

    def ask_key(self) -> str | None:
        """The AI service's key in force now, or None."""
        return self._ask_environ().get(self.ask_key_name())

    def _cloud_client(self, settings, api_key: str | None = None):
        from finhive_app.infrastructure.llm.openai_compat_client import OpenAICompatClient

        return OpenAICompatClient(
            settings, api_key=api_key or self._ask_environ().get(settings.api_key_env)
        )

    # --- metrics and health (lane I, ARB D-19 items 19-21) ------------------

    def metrics_store(self):
        """The local metrics store (use-case and agent-turn events, 90-day
        retention). Built once per Container."""
        store = getattr(self, "_metrics_store_instance", None)
        if store is None:
            from finhive_app.infrastructure.repositories.sqlalchemy_metrics_store import (
                SqlAlchemyMetricsStore,
            )

            store = SqlAlchemyMetricsStore(DatabaseSession.get_session, background=True)
            self._metrics_store_instance = store
        return store

    def build_shared_objects(self) -> None:
        """Build the lazily created objects that the API's request threads share, on THIS
        thread (the Qt thread). Their getters build on first use with no lock, and some call
        `upgrade_to_head`: left to the first requests, several worker threads would each build
        their own copy and each run the upgrade check. Call before the API's server starts.
        Add a line here for every new shared lazy getter."""
        self.identity_provider()
        self.password_service()
        self.memberships()
        self.get_spend_meter()

    def upgrade_ledger(self) -> None:
        """Bring the ledger to the latest Alembic revision (`reports.owner_edited`,
        the metrics tables). RAISES on failure: `main.py` Step 3d turns that into
        a refusal to start, because every read of `reports` names the new column.
        Call after `DatabaseSession.initialize`."""
        from finhive_app.infrastructure.alembic_migrations import (
            ledger_upgrade_lock,
            pending_upgrade,
            upgrade_to_head,
        )

        engine = DatabaseSession.get_engine()
        # #111: one process upgrades while another waits. What is pending is asked INSIDE the
        # lock, so a process that waited finds the ledger at head, backs nothing up, and goes on.
        with ledger_upgrade_lock(engine):
            span = pending_upgrade(engine)
            if span is not None:
                self._backup_before_upgrade(engine, span)
            upgrade_to_head(engine)
            if engine.dialect.name != "sqlite":
                # C2 review S5: a table `create_all` made after migration 0013 has RLS off until
                # something turns it on. Idempotent, so it runs at every upgrade, under the lock.
                from finhive_app.infrastructure.database import row_security

                with engine.begin() as connection:
                    row_security.enable_row_level_security(connection)

    def _backup_before_upgrade(self, engine, span: tuple[str, str]) -> None:
        """Copy the ledger to `backups/` before a pending migration runs on it (a migration may
        drop a table). A failed copy stops the upgrade: it raises `LedgerBackupError`, a fixed
        sentence with no path and no cause, which start-up reports as a failed upgrade."""
        from datetime import datetime
        from pathlib import Path

        if engine.dialect.name != "sqlite":
            # A server database (lane PG) is not a file this app can copy: its provider's backups
            # (Supabase's daily backups or point-in-time recovery) cover the upgrade instead.
            import logging

            logging.getLogger(__name__).info(
                "Ledger upgrade %s to %s on a server database: no file copy taken", *span
            )
            return
        name = f"pre-migration-{span[0]}-to-{span[1]}-{datetime.now():%Y%m%d_%H%M%S}"
        try:
            self.backup_service.create_backup(Path(str(engine.url.database)), name=name)
        except Exception:  # noqa: BLE001 - replaced by a message that carries nothing from it
            raise LedgerBackupError from None

    def start_metrics(self) -> None:
        """Run once at app start, after `upgrade_ledger`: fold raw events older
        than 90 days into the daily totals, time every use-case call, and record
        each agent turn's metrics. Never raises: a metrics fault must not stop
        the app. Metric writes go through a background writer, so a locked
        ledger never slows a use-case call."""
        import logging

        from finhive_app.application.health_metrics import (
            TurnMetricsRecorder,
            instrument_use_cases,
        )
        from finhive_app.application.use_cases.health.timed_use_cases import (
            TIMED_USE_CASES,
        )

        log = logging.getLogger(__name__)
        try:
            store = self.metrics_store()
            store.prune()
            instrument_use_cases(store, TIMED_USE_CASES)
            if not isinstance(self.turn_recorder, TurnMetricsRecorder):
                self.turn_recorder = TurnMetricsRecorder(self.turn_recorder, store)
        except Exception as exc:  # noqa: BLE001
            log.warning("metrics not started: %s", type(exc).__name__)

    # ---- the master key: status, rotation, backup (lane W-ACCT; Q139 to Q149) ----------------

    def key_store(self):
        """Where the master key is kept now: the owner's saved place, else the data folder's
        key file. Loading, rotation and the key backup all go through it (lane KEY, Q212)."""
        from finhive_app import config
        from finhive_app.infrastructure.security import key_custody

        return key_custody.current_store(config.key_location_file(), config.KEY_FILE)

    def _key_rotation_calls(self) -> dict:
        """What `key_rotation.rotate` / `at_start_up` act on, for this app: the ledger engine,
        the key file, a backup named for the rotation, this process's single-instance slot
        (Q146), the ring swap, and the sign-in key rotation that follows (Q141)."""
        import os
        from datetime import datetime
        from pathlib import Path

        from finhive_app import config
        from finhive_app.infrastructure import single_instance

        engine = DatabaseSession.get_engine()

        def backup():
            name = f"before-key-rotation-{datetime.now():%Y%m%d_%H%M%S}"
            return self.backup_service.create_backup(Path(str(engine.url.database)), name=name)

        def others_alive() -> bool:
            # Fails closed (review N1): a process that holds no slot cannot see another
            # FinHive, so it counts as "another may be open" and the rotation is refused.
            slot = single_instance.process_slot()
            return slot is None or slot.others_alive()

        def adopt(ring) -> None:
            self._key_ring = ring
            set_active_key_ring(ring)

        def after() -> None:
            rotate_signing = getattr(self.identity_provider(), "rotate_signing_key", None)
            if rotate_signing is not None:
                rotate_signing()

        return {
            "engine": engine,
            "key_file": config.KEY_FILE,
            "backup": backup,
            "env": os.environ,
            "today": self.clock.today(),
            "others_alive": others_alive,
            "adopt_ring": adopt,
            "after": after,
            "store": self.key_store(),
        }

    def key_status(self):
        """The Account page's key section: where the key lives, its version, the rotation
        dates and the banner (`key_rotation.KeyStatus`)."""
        import os

        from finhive_app import config
        from finhive_app.infrastructure.security import key_rotation

        return key_rotation.status(
            key_file=config.KEY_FILE,
            env=os.environ,
            today=self.clock.today(),
            version=self.get_key_ring().current_version,
            hosted=self._hosted_key_state(),
        )

    # ---- the hosted key's due date and reminders (lane KEYDUE, Q199) ------------------------

    def _hosted_key_state(self):
        """The hosted ledger's key row, or None: not hosted, not a server ledger, or no row yet.
        The desktop and a SQLite ledger always get None, so their status is unchanged."""
        from finhive_app import config
        from finhive_app.infrastructure.security import hosted_key_state

        if not config.hosted_mode():
            return None
        return hosted_key_state.read(DatabaseSession.get_engine())

    def start_hosted_key_state(self) -> None:
        """First hosted start: a ledger with no rotation date counts a year from today. Never
        raises (start-up goes on; the next start tries again)."""
        import logging

        from finhive_app import config
        from finhive_app.infrastructure.security import hosted_key_state

        if not config.hosted_mode():
            return
        try:
            hosted_key_state.ensure(
                DatabaseSession.get_engine(),
                today=self.clock.today(),
                key_version=self.get_key_ring().current_version,
            )
        except Exception as exc:  # noqa: BLE001 - a fixed line; the type only
            logging.getLogger(__name__).error(
                "hosted key date not started (%s)", type(exc).__name__
            )

    def key_reminders_available(self) -> bool:
        """True on a hosted server ledger at the head (the address list has a table to live in)."""
        from finhive_app import config
        from finhive_app.infrastructure.security import hosted_key_state

        return config.hosted_mode() and hosted_key_state.is_available(
            DatabaseSession.get_engine()
        )

    def key_reminder_email_configured(self) -> bool:
        """True when the mail sender and its app password are set (never their values)."""
        from finhive_app import config

        return config.smtp_settings() is not None

    def key_reminder_addresses(self) -> list[str]:
        """The owner's reminder addresses (owner routes only)."""
        from finhive_app.infrastructure.security import hosted_key_state

        return list(hosted_key_state.addresses(DatabaseSession.get_engine()))

    def key_reminder_waiting(self) -> list[str]:
        """The addresses that have not confirmed yet (owner routes only)."""
        from finhive_app.infrastructure.security import hosted_key_state

        return list(hosted_key_state.waiting_addresses(DatabaseSession.get_engine()))

    def set_key_reminder_addresses(
        self, addresses: list[str], mail_sender=None
    ) -> tuple[list[str], str]:
        """Replace the list; each NEW address gets one confirmation email (Q203). Returns the
        stored list and the mail outcome: `none` (nothing new), `sent`, `not_configured` or
        `failed` (the addresses are saved either way; the owner can resend). `mail_sender` is for
        tests; None builds the Gmail sender from the environment. Raises `InvalidAddressesError`
        or `RotationRefused("not_hosted")`."""
        from finhive_app.infrastructure.security import (
            hosted_key_state,
            key_reminders,
            key_rotation,
        )

        if not self.key_reminders_available():
            raise key_rotation.RotationRefused("not_hosted")
        stored, codes = hosted_key_state.replace_addresses(
            DatabaseSession.get_engine(), addresses, today=self.clock.today()
        )
        if not codes:
            return stored, "none"
        sender = mail_sender if mail_sender is not None else key_reminders.sender_from_environment()
        # One send is bounded (`SEND_BUDGET_SECONDS`); so is the whole call: an address not reached
        # in time counts as `failed` and the owner sends it a new code.
        deadline = time.monotonic() + key_reminders.SEND_BUDGET_SECONDS
        results = {
            key_reminders.send_confirmation(sender, a, c)
            if time.monotonic() < deadline
            else "failed"
            for a, c in codes.items()
        }
        for outcome in ("failed", "not_configured"):
            if outcome in results:
                return stored, outcome
        return stored, "sent"

    def confirm_key_reminder(self, address: str, code: str) -> bool:
        """The owner typed the code that the address was sent. True once; False for anything else
        (wrong, expired, void, not waiting)."""
        from finhive_app.infrastructure.security import hosted_key_state, key_rotation

        if not self.key_reminders_available():
            raise key_rotation.RotationRefused("not_hosted")
        return hosted_key_state.confirm(DatabaseSession.get_engine(), address, code)

    def resend_key_reminder_confirmation(self, address: str, mail_sender=None) -> str:
        """A new code to a waiting address. Returns `sent`, `failed`, `not_configured`,
        `too_soon`, `unknown` (not on the list) or `confirmed` (nothing to do)."""
        from finhive_app.infrastructure.security import (
            hosted_key_state,
            key_reminders,
            key_rotation,
        )

        if not self.key_reminders_available():
            raise key_rotation.RotationRefused("not_hosted")
        sender = mail_sender if mail_sender is not None else key_reminders.sender_from_environment()
        if sender is None:  # no code is made when it could not be sent
            return "not_configured"
        outcome, code = hosted_key_state.reissue(DatabaseSession.get_engine(), address)
        if code is None:
            return outcome
        return key_reminders.send_confirmation(sender, address.strip().lower(), code)

    def send_key_reminder(self, sender=None) -> str:
        """The daily check: send the reminder due today, if any (`key_reminders.send_due`).
        `sender` is the mail sender; None builds the Gmail one from the environment, or sends
        nothing when no password is set. Returns a fixed outcome word; never raises."""
        from finhive_app import config
        from finhive_app.infrastructure.security import key_reminders

        if not config.hosted_mode():
            return "not_hosted"
        return key_reminders.send_due(
            DatabaseSession.get_engine(),
            today=self.clock.today(),
            sender=sender if sender is not None else key_reminders.sender_from_environment(),
        )

    def _record_key_check(self) -> None:
        """After a finished rotation the saved place's check values name the new key too."""
        from finhive_app import config
        from finhive_app.infrastructure.security import key_custody
        from finhive_app.infrastructure.security.key_store import KeyStoreError

        location_file = config.key_location_file()
        try:
            values = key_custody.read_matching(self.key_store(), self.get_key_ring())
        except (OSError, KeyStoreError):
            return  # the next good start records it
        key_custody.record_check(location_file, config.KEY_FILE, values)

    def rotate_key(self) -> int:
        """"Rotate now": the new version, or `key_rotation.RotationRefused`. A hosted service
        takes its key from the environment and keeps its ledger in a server database: it is
        rotated with `tools.rotate_server_key` (lane KEYROT), so this refuses before it
        touches a key, a backup or a row."""
        from finhive_app import config
        from finhive_app.infrastructure.security import key_rotation

        if config.hosted_mode():
            raise key_rotation.RotationRefused("server_ledger")
        ring = self.get_key_ring()
        with self.key_lock:
            version = key_rotation.rotate(in_use=ring, **self._key_rotation_calls())
            self._record_key_check()
            return version

    def rotate_key_at_start(self) -> str:
        """Start-up (desktop and FinHive Web, Q147): finish a rotation that was cut off, rotate
        when 90 days have passed. Never raises; call after `upgrade_ledger`."""
        import logging

        from finhive_app.infrastructure.security import key_rotation

        try:
            ring = self.get_key_ring()
            calls = self._key_rotation_calls()
        except Exception as exc:  # noqa: BLE001 - start-up goes on
            logging.getLogger(__name__).error(
                "key rotation not checked at start-up (%s)", type(exc).__name__
            )
            return "failed"
        outcome = key_rotation.at_start_up(ring=ring, **calls)
        if outcome in ("finished", "rotated"):
            self._record_key_check()
        return outcome

    def export_key_backup(self, owner_id: str | None = None) -> tuple[str, str, str]:
        """(file name, the 6-word passphrase, the backup file's text) for the key file. The
        passphrase is shown once and never stored. Refuses a key from the environment with
        `RotationRefused("key_from_environment")`."""
        import os

        from finhive_app import config
        from finhive_app.infrastructure.auth.passphrase import generate_backup_passphrase
        from finhive_app.infrastructure.security import key_backup, key_custody, key_rotation
        from finhive_app.infrastructure.security.key_provider import key_source
        from finhive_app.infrastructure.security.key_store import KeyStoreError

        if key_source(os.environ) == "environment":
            raise key_rotation.RotationRefused("key_from_environment")
        ring = self.get_key_ring()
        today = self.clock.today()
        words = generate_backup_passphrase()
        try:
            values = key_custody.read_matching(self.key_store(), ring)
        except KeyStoreError:
            raise key_rotation.RotationRefused("key_not_there") from None
        text = key_backup.export_backup(values, words)
        if owner_id is not None:  # the move asks for two of these words back
            self.backup_proof.made(owner_id, values, words)
        key_rotation.record_backup_export(
            config.KEY_FILE, today, version=ring.current_version
        )
        return key_backup.backup_filename(today), words, text

    def move_key(
        self, owner_id: str, folder_text: str, typed_words: Sequence[str], user_number: int | None
    ) -> Moved:
        """Give the key a new place (Q214). The owner saved a backup and typed two of its words
        first. Raises `PlaceRefused`, `MoveRefused` or `RotationRefused`."""
        import os

        from finhive_app import config
        from finhive_app.infrastructure.security import (
            key_custody,
            key_location,
            key_log,
            key_move,
            key_rotation,
        )
        from finhive_app.infrastructure.security.key_provider import key_source
        from finhive_app.infrastructure.security.key_store import KeyStoreError

        if key_source(os.environ) == "environment":
            raise key_rotation.RotationRefused("key_from_environment")
        if config.database_url_setting(os.environ):
            raise key_rotation.RotationRefused("server_ledger")
        ring = self.get_key_ring()
        folder = key_location.check_new_place(folder_text)
        location_file = config.key_location_file()
        with self.key_lock:
            try:
                source = self.key_store()
                values = key_custody.read_matching(source, ring)
            except (OSError, KeyStoreError):
                raise key_move.MoveRefused("key_not_there") from None
            self.backup_proof.check(owner_id, values, typed_words)
            first = not key_location.is_saved(location_file)
            outcome = key_move.move(
                source=source,
                folder=folder,
                ring=ring,
                location_file=location_file,
                dbs=[config.DB_PATH],
                key_file=config.KEY_FILE,
            )
            self.backup_proof.forget(owner_id)
        key_rotation.record_backup_saved(config.KEY_FILE)  # the two words prove it was saved
        key_log.record(config.KEY_FILE.parent, "set" if first else "moved", user_number)
        return replace(outcome, left_finhive=first)

    def confirm_key_backup_saved(self) -> None:
        """The owner wrote down the passphrase of the backup they downloaded: only this clears
        the "download a new key backup" banner (Q183, review N4). Refuses a key from the
        environment with `RotationRefused("key_from_environment")`."""
        import os

        from finhive_app import config
        from finhive_app.infrastructure.security import key_rotation
        from finhive_app.infrastructure.security.key_provider import key_source

        if key_source(os.environ) == "environment":
            raise key_rotation.RotationRefused("key_from_environment")
        key_rotation.record_backup_saved(config.KEY_FILE)

    def forget_keys(self) -> None:
        """After `shutdown()`, for a lock (Q243): drop everything here that holds a key, or can
        make one again. This Container is not used afterwards."""
        for name in list(self.__dict__):
            delattr(self, name)

    def shutdown(self) -> None:
        """Stop the background work, then release the ledger. Call once when the app or the
        API ends, and in every test that built a Container.

        THE ORDER IS THE POINT: the metrics writer commits on the ledger's engine from its own
        thread, so it is closed and joined BEFORE the engine is disposed. If the writer will
        not stop in time, the engine is left alone (a leaked connection is harmless; a
        disposed one under a live commit crashes SQLite). Safe to call twice. Never raises."""
        import logging

        from finhive_app.application.health_metrics import uninstall_use_case_timing

        log = logging.getLogger(__name__)
        store = getattr(self, "_metrics_store_instance", None)
        stopped = True
        try:
            if store is not None and hasattr(store, "close"):
                stopped = store.close()
            uninstall_use_case_timing()
        except Exception as exc:  # noqa: BLE001
            stopped = False
            log.warning("metrics not stopped cleanly: %s", type(exc).__name__)
        if not stopped:
            log.warning("metrics writer still running: the ledger engine is left open")
            return
        spend = getattr(self, "_spend_meter_instance", None)
        if spend is not None:
            spend.close()
        try:
            DatabaseSession.get_engine().dispose()
        except Exception as exc:  # noqa: BLE001 - no engine, or already gone
            log.debug("engine not disposed: %s", type(exc).__name__)

    def get_health_snapshot(self):
        """The Health view's use case."""
        from finhive_app.application.use_cases.health.get_health_snapshot import (
            GetHealthSnapshot,
        )

        def cap():
            from finhive_app.application.agent.llm_port import LLMConfigError
            from finhive_app.infrastructure.llm.settings import (
                DEFAULT_CAP_USD,
                load_router_settings,
            )

            try:
                return load_router_settings().monthly_cap_usd
            except LLMConfigError:  # no settings file yet: the default cap applies
                return DEFAULT_CAP_USD

        return GetHealthSnapshot(
            self.metrics_store(), self.get_spend_meter().month_to_date_usd, cap
        )
