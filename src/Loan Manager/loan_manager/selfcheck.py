"""Launcher self-check: `python -m loan_manager.selfcheck`.

Runs the web service's real startup path (`web_service.main`) against a throwaway data folder on
a free port, asks it whether it answers, stops it, and exits 0 when it did. It never reads or
writes the real `data/` folder or the real master key: the data folder, database and key
variables are all pointed at a temporary folder before any app module is imported.
"""
from __future__ import annotations

import _thread
import logging
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path

# Variables that would point the app at a real ledger or a real key.
_REAL_STATE_VARS = (
    "FINHIVE_DB_PATH",
    "FINHIVE_KEY_VERSION",
    "FINHIVE_DEMO_DB",
    "FINHIVE_DATABASE_URL",  # a server ledger is a real ledger too
)


def is_selfcheck_run() -> bool:
    """True when this process runs under the launcher self-check: the flag is set and a
    throwaway data folder is given. The service (`web_service`) then takes any free port."""
    return os.environ.get("FINHIVE_SELFCHECK") == "1" and bool(os.environ.get("FINHIVE_DATA_DIR"))


def prepare_environment(data_dir: Path) -> None:
    """Point the process at `data_dir` and away from any real key or ledger."""
    for name in list(os.environ):
        if name in _REAL_STATE_VARS or name.startswith("FINHIVE_MASTER_KEY_V"):
            del os.environ[name]
    os.environ["FINHIVE_DATA_DIR"] = str(data_dir)
    os.environ["FINHIVE_SELFCHECK"] = "1"


def _serve_once() -> int:
    """Start the service, ask it once, stop it. 0 when it answered and stopped cleanly."""
    from loan_manager import web_service

    answered: list[bool] = []

    def ask_then_stop(address: str) -> None:
        # The service calls this where it would open the browser: it is serving by then.
        try:
            port = int(address.rstrip("/").rsplit(":", 1)[1])
            answered.append(web_service.finhive_answers(port, timeout=10))
        finally:
            _thread.interrupt_main(signal.SIGINT)  # what Ctrl+C does: a graceful stop

    code = web_service.main(["--open-browser"], open_url=ask_then_stop)
    if code != 0:
        return code
    return 0 if answered == [True] else 1


def run() -> int:
    data_dir = Path(tempfile.mkdtemp(prefix="finhive-selfcheck-"))
    try:
        prepare_environment(data_dir)
        from loan_manager import config
        from loan_manager.api.static_web import default_web_dist

        if config.DATA_DIR.resolve() != data_dir.resolve():
            print("SELFCHECK FAILED: data folder is not the throwaway one", file=sys.stderr)
            return 2
        code = _serve_once()
        if code != 0:
            print(f"SELFCHECK FAILED: the web service did not answer ({code})", file=sys.stderr)
            return code
        if not (default_web_dist() / "index.html").is_file():
            print("NOTE: the web app is not built (web/dist). Build it before using FinHive.")
        print("SELFCHECK OK")
        return 0
    finally:
        logging.shutdown()  # Windows cannot delete a log file that is still open
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(run())
