"""What the API does at start-up and shutdown, run from the FastAPI lifespan (wave 2, lane P).

It mirrors the desktop's `main.py` steps 2 to 3e, without Qt: the ledger, the key, the
refusals, the Alembic upgrade, the metrics. A step that fails raises `StartupError`, the
lifespan fails, and uvicorn exits before it opens a socket: nothing serves. No step sits
inside a guard that swallows its error (lane I's lesson).

Nothing here runs at import time. `loan_manager.api.app` imports this module, and tests import
`app`, so the ledger, the key file and the disk are touched only when the lifespan starts.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI

logger = logging.getLogger(__name__)


class StartupError(RuntimeError):
    """The API refused to start. The message names the step and the error TYPE only."""


def _refuse(step: str, exc: BaseException | None = None) -> StartupError:
    detail = f" ({type(exc).__name__})" if exc is not None else ""
    logger.error("API start-up refused: %s%s", step, detail)
    return StartupError(f"{step}{detail}")


def start_runtime(app: FastAPI) -> Any:
    """Build the Container and the services, with the SAME ledger-integrity steps as the
    desktop's `main.py`, in the same order, reusing its functions. Returns the Container."""
    from loan_manager import config
    from loan_manager.container import Container
    from loan_manager.infrastructure.database.session import DatabaseSession
    from loan_manager.infrastructure.logging.logger import setup_logging
    from loan_manager.infrastructure.migrations.add_report_proposal_columns import (
        needs_migration as needs_report_proposal_migration,
    )
    from loan_manager.infrastructure.migrations.encrypt_existing_rows import (
        needs_migration as needs_encryption_migration,
    )
    from loan_manager.infrastructure.security.key_provider import KeyConfigurationError
    from loan_manager.main import (
        check_recovery_file,
        recompute_statuses,
        warn_if_data_dir_overridden,
    )

    setup_logging()
    warn_if_data_dir_overridden()

    # main.py step 1: an approval-recovery file means an approval was in progress. Like the
    # desktop, warn and carry on; the health route reports it. A file that cannot even be
    # inspected stops start-up.
    try:
        app.state.recovery_pending = check_recovery_file()
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError, nothing serves
        raise _refuse("the approval recovery file could not be checked", exc) from None

    DatabaseSession.initialize()
    container = Container()

    # The master key must be usable before anything can write (main.py step 3a).
    try:
        container.get_key_ring()
    except KeyConfigurationError as exc:
        raise _refuse("the encryption key is not usable", exc) from None

    # A ledger that predates encryption or report proposals is migrated by hand, never by the
    # server (main.py steps 3b and 3c): refuse and say which.
    if needs_encryption_migration(config.DB_PATH):
        raise _refuse("the ledger predates encryption at rest: run the migration from the desktop")
    if needs_report_proposal_migration(config.DB_PATH):
        raise _refuse("the ledger predates report proposals: run the migration from the desktop")

    # Step 3d. Every read of `reports` names a column this adds, so a failed upgrade must stop
    # start-up. It is NOT inside a try that continues.
    try:
        container.upgrade_ledger()
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError, nothing serves
        raise _refuse("the ledger could not be upgraded", exc) from None

    # Step 3e: never raises (a metrics fault must not stop the app).
    container.start_metrics()
    app.state.metrics = container.metrics_store()

    # Step 4: statuses follow the dates, not what was stored (CLAUDE.md). A read route must
    # never serve a loan that went overdue since the last launch.
    try:
        recompute_statuses(container)
    except Exception as exc:  # noqa: BLE001 - re-raised as StartupError, nothing serves
        raise _refuse("the loan statuses could not be recomputed", exc) from None
    return container


def stop_runtime(app: FastAPI) -> None:
    """Flush queued metrics, take the use-case timing off the classes, stop the writer thread
    and release the ledger. Best effort: shutdown must finish, and nothing may stay live."""
    from loan_manager.application.health_metrics import uninstall_use_case_timing
    from loan_manager.infrastructure.database.session import DatabaseSession

    sink = getattr(app.state, "metrics", None)
    try:
        if sink is not None and hasattr(sink, "flush"):
            sink.flush()
        uninstall_use_case_timing()
        if sink is not None and hasattr(sink, "close"):
            sink.close()
        DatabaseSession.get_engine().dispose()
    except Exception as exc:  # noqa: BLE001
        logger.warning("API shutdown was not clean: %s", type(exc).__name__)
    app.state.metrics = None
