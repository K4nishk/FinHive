"""Launcher self-check: `python -m loan_manager.selfcheck`.

Runs the real startup path (`main.main()`) offscreen against a throwaway data
folder, and exits 0 once the main window has shown and the event loop has quit.
It never reads or writes the real `data/` folder or the real master key: the
data folder, database and key variables are all pointed at a temporary folder
before any app module is imported.
"""
from __future__ import annotations

import os
import shutil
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
    throwaway data folder is given. The desktop (`main`) and the service (`web_service`) both
    read it here, so the service never imports the desktop's entry point."""
    return os.environ.get("FINHIVE_SELFCHECK") == "1" and bool(os.environ.get("FINHIVE_DATA_DIR"))


def prepare_environment(data_dir: Path) -> None:
    """Point the process at `data_dir` and away from any real key or ledger."""
    for name in list(os.environ):
        if name in _REAL_STATE_VARS or name.startswith("FINHIVE_MASTER_KEY_V"):
            del os.environ[name]
    os.environ["FINHIVE_DATA_DIR"] = str(data_dir)
    os.environ["FINHIVE_SELFCHECK"] = "1"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def run() -> int:
    data_dir = Path(tempfile.mkdtemp(prefix="finhive-selfcheck-"))
    try:
        prepare_environment(data_dir)
        from loan_manager import config, main

        if config.DATA_DIR.resolve() != data_dir.resolve():
            print("SELFCHECK FAILED: data folder is not the throwaway one", file=sys.stderr)
            return 2
        try:
            main.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            if code != 0:
                print(f"SELFCHECK FAILED: startup exited with code {code}", file=sys.stderr)
            else:
                print("SELFCHECK OK")
            return code
        print("SELFCHECK FAILED: startup returned without starting the event loop", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(run())
