"""What the API does at start-up and shutdown, run from the FastAPI lifespan (wave 2, lane P).

It mirrors the desktop's `main.py` steps 2 to 3e, without Qt: the ledger, the key, the
refusals, the Alembic upgrade, the metrics. A step that fails raises `StartupError`, the
lifespan fails, and uvicorn exits before it opens a socket: nothing serves. No step sits
inside a guard that swallows its error (lane I's lesson).

Nothing here runs at import time. `finhive_app.api.app` imports this module, and tests import
`app`, so the ledger, the key file and the disk are touched only when the lifespan starts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI

logger = logging.getLogger(__name__)


class StartupError(RuntimeError):
    """The API refused to start. The message names the step and the error TYPE only."""


_BUSY_STEP = "another FinHive is still upgrading the ledger: start again soon"
LEDGER_NOT_OPENED_STEP = (
    "the ledger database could not be opened: check the database address, user and password, "
    "and that the database server is running"
)


def _refuse(step: str, exc: BaseException | None = None, what_to_do: str = "") -> StartupError:
    """`what_to_do` is shown to the person and never logged: it names their files."""
    detail = f" ({type(exc).__name__})" if exc is not None else ""
    logger.error("API start-up refused: %s%s", step, detail)
    return StartupError(f"{step}{detail}{what_to_do}")


NOT_DEMO_STEP = (
    "hosted mode starts only on a demo ledger until go-live: load the demo data, "
    "or set FINHIVE_GO_LIVE=1 when the owner has said go"
)
ALREADY_OPEN_STEP = "FinHive is already open: close it first"
# Q198: a server database is migrated only by the command, after the owner's backup. The service
# never runs a pending migration on it by itself: it refuses, and a deploy that forgot the step
# fails its start while Cloud Run keeps traffic on the previous revision.
KEY_NOT_THERE_STEP = "the encryption key is not at its saved place: plug in your key drive"
UPGRADE_PENDING_STEP = (
    "a ledger upgrade is pending on the server database: take the A6 backup, then run "
    "`python -m finhive_app.tools.upgrade_ledger --backup-confirmed` before starting the service"
)


def claim_process_slot() -> bool:
    """Q160 for the headless run (`uvicorn finhive_app.api.app:app`, review N1): hold this
    process's single-instance slot before the log, the key or the ledger. Returns True when it
    claimed one here (the lifespan releases it at the end), False when `web_service.main` already
    holds it. Another FinHive open, or a slot folder that cannot be used, is a StartupError."""
    from finhive_app.infrastructure import single_instance

    if single_instance.process_slot() is not None:
        return False
    try:
        single_instance.claim_for_process()
    except single_instance.AlreadyOpenError:
        raise _refuse(ALREADY_OPEN_STEP) from None
    except OSError as exc:
        raise _refuse("no single-instance slot", exc) from None
    return True


NO_PROXY_KEY_STEP = (
    "hosted mode needs FINHIVE_PROXY_KEY: the secret the Pages Function sends, so that each "
    "user has a rate-limit bucket of their own (without it every user shares one)"
)


SHORT_PROXY_KEY_STEP = (
    "FINHIVE_PROXY_KEY is too short: use at least 16 random characters, and the same value in the "
    "Pages project"
)
MIN_PROXY_KEY_LENGTH = 16  # who has this key chooses the address the rate limits count


# Fail closed (handoff 2026-12-19 step 2; Q201): real data signs in with Supabase only. A forgotten
# variable used to run local sign-in with no accounts: nobody could sign in, and the log showed
# nothing wrong. Local accounts on Cloud Run would also sit on a disk lost at each start. Before
# go-live (demo data) local stays possible. The throwaway demo never goes live.
GO_LIVE_NEEDS_PROVIDER_STEP = "a hosted go-live start needs FINHIVE_AUTH_PROVIDER=supabase"


WRONG_PUBLIC_ORIGIN_STEP = (
    "FINHIVE_PUBLIC_ORIGIN must be the site's origin and nothing more: https://, the host name, "
    "no port, no path, no trailing slash (or leave it unset)"
)


def _refuse_unsafe_hosted_settings() -> None:
    """Hosted mode only (H-FIX part 1 review, B1 and S1): no allowed hosts means the Host guard
    would answer nobody (T1), and no proxy key means every client is the proxy (T3). Both are a
    refusal to start, with a fixed sentence. The desktop never gets here."""
    from finhive_app import config

    if not config.hosted_mode():
        return
    if not config.hosted_allowed_hosts():
        from finhive_app.api.app import HOSTED_NO_HOSTS

        raise _refuse(HOSTED_NO_HOSTS)
    proxy_key = config.proxy_key()
    if proxy_key is None:
        raise _refuse(NO_PROXY_KEY_STEP)
    if len(proxy_key) < MIN_PROXY_KEY_LENGTH:
        raise _refuse(SHORT_PROXY_KEY_STEP)
    if config.public_origin_is_wrong():
        raise _refuse(WRONG_PUBLIC_ORIGIN_STEP)
    from finhive_app.infrastructure.auth.settings import hosted_auth_problem

    sign_in_problem = hosted_auth_problem()  # AUTHENV: a Supabase choice with a setting missing
    if sign_in_problem is not None:
        raise _refuse(sign_in_problem)
    from finhive_app.api.demo_ephemeral import demo_ephemeral

    # The demo keeps its own go-live refusal (demo_ephemeral.prepare), with its own sentence.
    if config.go_live() and not demo_ephemeral() and config.hosted_auth_provider() != "supabase":
        raise _refuse(GO_LIVE_NEEDS_PROVIDER_STEP)


def start_runtime(app: FastAPI) -> Any:
    """Build the Container and the services, with the SAME ledger-integrity steps as the
    desktop's `main.py`, in the same order, reusing its functions. Returns the Container."""
    from finhive_app.container import Container
    from finhive_app.housekeeping import check_recovery_file, warn_if_data_dir_overridden
    from finhive_app.infrastructure.alembic_migrations import LedgerUpgradeBusyError
    from finhive_app.infrastructure.database.database_url import DatabaseUrlError
    from finhive_app.infrastructure.database.schema import LedgerInPublicSchemaError
    from finhive_app.infrastructure.database.session import DatabaseSession
    from finhive_app.infrastructure.logging.logger import setup_logging

    _refuse_unsafe_hosted_settings()  # before anything is seeded, opened or written
    setup_logging()
    warn_if_data_dir_overridden()

    # DEMO ONLY (lane DEMO-CLOUD): in hosted mode with FINHIVE_DEMO_EPHEMERAL=1, seed the demo
    # ledger and accounts into the empty data folder first. A no-op everywhere else.
    from finhive_app.api import demo_ephemeral

    demo_ephemeral.prepare()

    # main.py step 1: an approval-recovery file means an approval was in progress. Like the
    # desktop, warn and carry on; the health route reports it. A file that cannot even be
    # inspected stops start-up.
    try:
        app.state.recovery_pending = check_recovery_file()
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError, nothing serves
        raise _refuse("the approval recovery file could not be checked", exc) from None

    # Lane KEY (Q213): a saved key place without the key opens no ledger at all.
    from finhive_app.infrastructure.security.key_custody import saved_key_problem

    if saved_key_problem() is not None:
        raise _refuse(KEY_NOT_THERE_STEP)

    try:
        DatabaseSession.initialize()
    except LedgerUpgradeBusyError:  # review N1: create_all waits for another start-up's lock
        raise _refuse(_BUSY_STEP) from None
    except LedgerInPublicSchemaError as exc:  # C2 review S4: fixed sentence and table names only
        raise _refuse(str(exc)) from None
    except DatabaseUrlError as exc:  # lane TLS: a fixed sentence naming a setting, never a value
        raise _refuse(str(exc)) from None
    except Exception:  # noqa: BLE001 - psycopg's text names the host and the user (rule 9)
        # STACK-FIX 3 (PG review S3): a wrong address, user or password, or a server that is down,
        # is one fixed sentence. No exception type, no driver text, nothing chained.
        raise _refuse(LEDGER_NOT_OPENED_STEP) from None
    container = Container()
    # From here the ledger is open, and the metrics writer may start. A step that refuses
    # must not leave either behind: shut down in the right order (writer first), then raise.
    try:
        _prepare(app, container)
    except BaseException:
        container.shutdown()
        raise
    return container


def _server_upgrade_is_pending() -> bool:
    from finhive_app.infrastructure.alembic_migrations import pending_upgrade_on_server
    from finhive_app.infrastructure.database.session import DatabaseSession

    return pending_upgrade_on_server(DatabaseSession.get_engine()) is not None


def _warn_about_tables_without_rls() -> None:
    """Hosted mode on a server database: name (tables only) any `finhive` table whose row-level
    security is off after the upgrade turned it on everywhere it could (C2 review S5). A warning,
    not a refusal: the owner role still reads and writes; the Data API roles are what it guards."""
    from finhive_app import config
    from finhive_app.infrastructure.database.row_security import tables_without_rls
    from finhive_app.infrastructure.database.session import DatabaseSession

    if not config.hosted_mode():
        return
    try:
        bare = tables_without_rls(DatabaseSession.get_engine())
    except Exception as exc:  # noqa: BLE001 - a check that cannot run must not stop start-up
        logger.warning("row-level security could not be checked (%s)", type(exc).__name__)
        return
    if bare:
        logger.warning("tables without row-level security: %s", ", ".join(bare))


def _prepare(app: FastAPI, container: Any) -> None:
    from finhive_app import config
    from finhive_app.housekeeping import (
        encryption_steps,
        recompute_statuses,
        report_proposal_steps,
    )
    from finhive_app.infrastructure.alembic_migrations import LedgerUpgradeBusyError
    from finhive_app.infrastructure.migrations.add_report_proposal_columns import (
        needs_migration as needs_report_proposal_migration,
    )
    from finhive_app.infrastructure.migrations.encrypt_existing_rows import (
        needs_migration as needs_encryption_migration,
    )
    from finhive_app.infrastructure.security.key_provider import KeyConfigurationError
    from finhive_app.infrastructure.seed.demo_marker import holds_demo_marker

    # The master key must be usable before anything can write (main.py step 3a).
    try:
        container.get_key_ring()
    except KeyConfigurationError as exc:
        raise _refuse("the encryption key is not usable", exc) from None

    # Q198: in hosted mode a server database is never upgraded by the service itself. Before
    # anything upgrades, rotates or writes (a brand-new empty ledger is exempt).
    if config.hosted_mode() and _server_upgrade_is_pending():
        raise _refuse(UPGRADE_PENDING_STEP)

    # Hosted mode (T12): demo data only, until the owner sets go-live. Checked before anything
    # upgrades, rotates or writes the ledger.
    if config.hosted_mode() and not config.go_live():
        with container.get_uow() as uow:
            if not holds_demo_marker(uow.session):
                raise _refuse(NOT_DEMO_STEP)

    # A ledger that predates encryption or report proposals is migrated by hand, never by the
    # service: refuse, say which, and on this PC say how.
    if needs_encryption_migration(config.DB_PATH):
        steps = "" if config.hosted_mode() else encryption_steps(config.DB_PATH, config.KEY_FILE)
        raise _refuse(
            "the ledger predates encryption at rest and must be migrated once, by hand",
            what_to_do=steps,
        )
    if needs_report_proposal_migration(config.DB_PATH):
        steps = "" if config.hosted_mode() else report_proposal_steps(config.DB_PATH)
        raise _refuse(
            "the ledger predates report proposals and must be migrated once, by hand",
            what_to_do=steps,
        )

    # Step 3d. Every read of `reports` names a column this adds, so a failed upgrade must stop
    # start-up. It is NOT inside a try that continues.
    try:
        container.upgrade_ledger()
    except LedgerUpgradeBusyError:  # another process held the upgrade lock the whole wait (#111)
        raise _refuse(_BUSY_STEP) from None
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError, nothing serves
        raise _refuse("the ledger could not be upgraded", exc) from None

    _warn_about_tables_without_rls()

    # Step 3d2 (lane W-ACCT, Q147): the key rotation check, as main.py. Never raises.
    container.rotate_key_at_start()

    # Lane KEYDUE (Q199): a hosted ledger with no key date counts a year from this first start.
    container.start_hosted_key_state()

    # Step 3e: never raises (a metrics fault must not stop the app).
    container.start_metrics()
    app.state.metrics = container.metrics_store()

    # Step 4: statuses follow the dates, not what was stored (CLAUDE.md). A read route must
    # never serve a security that went overdue since the last launch.
    try:
        recompute_statuses(container)
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError, nothing serves
        raise _refuse("the security statuses could not be recomputed", exc) from None


def stop_runtime(app: FastAPI, container: Any) -> None:
    """End of the app: `Container.shutdown()` closes and joins the metrics writer, takes the
    use-case timing off the classes, THEN disposes the engine. Never raises."""
    container.shutdown()
    app.state.metrics = None



# ---- the report expiry purge (wave 4, lane DEL; Q121 to Q123) ------------------------------

# About once an hour while the API runs. A report whose time ran out while nothing was running
# goes at the next start (the lifespan runs the purge once before it serves).
PURGE_EVERY_SECONDS = 3600.0


def purge_expired(container: Any) -> int:
    """Delete every expired report once (`PurgeExpiredReports`, with the container's clock).
    Returns how many went. Never raises: a purge that fails (the ledger busy past its timeout,
    say) logs the error TYPE only and is tried again at the next tick."""
    try:
        return purge_expired_or_raise(container)
    except Exception as exc:  # noqa: BLE001 - the API keeps serving; the next tick tries again
        logger.warning("report expiry purge failed (%s)", type(exc).__name__)
        return 0


def purge_expired_or_raise(container: Any) -> int:
    """The purge itself: how many reports went, and any failure raised. The scheduler endpoint
    uses this one, so a purge that keeps failing shows as a failed call (lane HFIX-FU, hfix1 S4);
    `purge_expired` above wraps it for the callers that must keep going."""
    from finhive_app.application.use_cases.reports.purge_expired_reports import (
        purge_expired_reports,
    )

    return len(purge_expired_reports(container.get_uow, container.clock))


async def purge_on_timer(purge: Callable[[], Any], wait: Callable[[], Awaitable[Any]]) -> None:
    """After each `wait()`, run `purge` on a worker thread (it does ledger I/O), until the task
    is cancelled. `wait` is injected: the app passes an hour's `asyncio.sleep`, a test passes a
    function that moves its own clock on and returns at once.

    A cancel that lands while a purge runs waits for that purge to end before it goes on: the
    worker thread cannot be stopped mid-transaction, and the caller disposes the engine next
    (`stop_runtime`), which must never happen under a live write (lane DEL fix cycle, S2)."""
    while True:
        await wait()
        running = asyncio.ensure_future(asyncio.to_thread(purge))
        try:
            await asyncio.shield(running)
        except asyncio.CancelledError:
            await running
            raise
