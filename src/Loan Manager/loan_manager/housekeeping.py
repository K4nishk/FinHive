"""Start-up checks and ledger upkeep that every FinHive entry point shares. No UI toolkit here.

The web service and the API used to take these from the desktop's `main.py` (Q208).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from loan_manager.infrastructure.logging.logger import get_logger
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService

logger = get_logger(__name__)


def warn_if_data_dir_overridden(env: dict[str, str] | None = None) -> bool:
    """FINHIVE_DATA_DIR points the app at another data folder. Set by mistake,
    the app opens an empty ledger and looks as if the data has gone, so say so
    in the log every time (ARB D-19 review, decision 5). Returns True if set."""
    import os

    from loan_manager.config import DATA_DIR

    value = (env if env is not None else os.environ).get("FINHIVE_DATA_DIR", "").strip()
    if value:
        logger.warning(
            "FINHIVE_DATA_DIR is set, so the app is using another data folder: %s", DATA_DIR
        )
    return bool(value)


def check_recovery_file() -> bool:
    """Is an approval-recovery file waiting? It means an approval was in progress when the app
    last closed. Warns (log and console) and returns True; False when there is none. A file that
    cannot be inspected raises, so a caller that must not serve (the API) stops."""
    if not RecoveryService().exists():
        return False
    logger.warning(
        "approval_recovery.tmp detected — an approval was in progress when the app last closed. "
        "Please check the Pending Approval queue and verify loan records."
    )
    print(
        "\nWARNING: An approval was in progress when the application last closed. "
        "Please check the Pending Approval queue and verify loan records.\n"
    )
    return True


def recompute_statuses(container: Any) -> int:
    """Recompute every loan's status from its dates, overriding the stored one (CLAUDE.md: it
    runs on every launch). Returns how many loans changed."""
    from loan_manager.application.use_cases.loans.recompute_statuses import RecomputeAllStatuses

    updated = RecomputeAllStatuses(container.get_uow, clock=container.clock).execute()
    logger.info(f"Recomputed statuses for {updated} loans")
    return updated


class DailyStatusRecompute:
    """Statuses follow the dates, and a service can run for days. Call `run()` often (the hourly
    job does): it recomputes when the date has changed since its last successful run."""

    def __init__(self, container: Any) -> None:
        self._container = container
        self._done_for: date | None = None

    def run(self) -> None:
        """Never raises: a run that fails logs the error TYPE only and the next call retries."""
        try:
            today = self._container.clock.today()
            if today == self._done_for:
                return
            recompute_statuses(self._container)
        except Exception as exc:  # noqa: BLE001 - the service keeps serving
            logger.warning("status recompute failed (%s)", type(exc).__name__)
            return
        self._done_for = today
