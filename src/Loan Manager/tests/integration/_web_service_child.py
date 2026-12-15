"""One run of `python -m loan_manager.web_service`, for `test_web_service_process.py` (lane SYNC).

Qt is blocked before anything is imported: every attempt to import PySide6 or shiboken6 is
recorded and refused. Then the service's own `main()` runs until it is stopped (the test sends
Ctrl+C). Afterwards it prints one JSON line: the exit code, the Qt imports attempted, the Qt
modules loaded and the threads still alive besides the main one.

Not a test (the leading underscore keeps pytest from collecting it).
usage: python _web_service_child.py [service arguments... | --import-only]
Environment: FINHIVE_DATA_DIR, FINHIVE_DB_PATH, FINHIVE_SELFCHECK=1 (serve on a free port).
"""
from __future__ import annotations

import json
import sys
import threading
import time

QT = ("PySide6", "shiboken6")
attempts: list[str] = []


class BlockQt:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in QT:
            attempts.append(name)
            raise ImportError(f"Qt is blocked in this process: {name}")
        return None


sys.meta_path.insert(0, BlockQt())

from loan_manager import web_service  # noqa: E402 - only after Qt is blocked

if sys.argv[1:] == ["--import-only"]:
    # Every platform runs this part (review N4, rule 19): the service's import and its start-up
    # path with Qt blocked, then the Container shut down. No server, so no Ctrl+C is needed.
    web_service.requested_port()
    container, _ = web_service.start_up()
    container.shutdown()
    print(
        "RESULT "
        + json.dumps(
            {
                "qt_attempts": attempts,
                "qt_modules": sorted(m for m in sys.modules if m.split(".")[0] in QT),
            }
        ),
        flush=True,
    )
    sys.exit(0)

code = web_service.main(sys.argv[1:], open_url=lambda url: print(f"OPEN {url}", flush=True))
deadline = time.monotonic() + 2.0  # a worker that is on its way out gets a moment to finish
others = [t for t in threading.enumerate() if t is not threading.main_thread()]
while others and time.monotonic() < deadline:
    others[0].join(deadline - time.monotonic())
    others = [t for t in threading.enumerate() if t is not threading.main_thread() and t.is_alive()]
print(
    "RESULT "
    + json.dumps(
        {
            "code": code,
            "qt_attempts": attempts,
            "qt_modules": sorted(m for m in sys.modules if m.split(".")[0] in QT),
            "threads": sorted(t.name for t in others),
        }
    ),
    flush=True,
)
