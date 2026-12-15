"""One process of `test_startup_upgrade_race.py` (#111): its own interpreter, its own engine, the
same ledger file. It stands where `main.py` step 3d stands: open the ledger, then
`Container.upgrade_ledger()`. It prints one JSON line: `{"ok": true}` or the error TYPE only.

Not a test (the leading underscore keeps pytest from collecting it).
usage: python _upgrade_race_child.py <db file> <ready file> <go file>
Environment: FINHIVE_DATA_DIR (the backups folder), FINHIVE_UPGRADE_LOCK_WAIT (seconds, optional).
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from loan_manager.container import Container
from loan_manager.infrastructure import alembic_migrations
from loan_manager.infrastructure.database.session import DatabaseSession

db, ready, go = (Path(a) for a in sys.argv[1:4])
if os.environ.get("FINHIVE_UPGRADE_LOCK_WAIT"):
    alembic_migrations.UPGRADE_LOCK_WAIT_SECONDS = float(os.environ["FINHIVE_UPGRADE_LOCK_WAIT"])
try:
    DatabaseSession.initialize(db)  # takes the upgrade lock around create_all (review N1, Q157)
except Exception as exc:  # noqa: BLE001 - the lock was held for the whole wait: report the type
    ready.write_text("ready")  # so the harness does not wait for a gate this process never reaches
    print(json.dumps({"ok": False, "error": type(exc).__name__}))
    sys.exit(1)
container = Container()
ready.write_text("ready")
while not go.exists():  # every process leaves the gate together
    time.sleep(0.001)
try:
    container.upgrade_ledger()
except Exception as exc:  # noqa: BLE001 - what main.py step 3d does: report the type, refuse
    print(json.dumps({"ok": False, "error": type(exc).__name__}))
    sys.exit(1)
finally:
    container.shutdown()
print(json.dumps({"ok": True}))
