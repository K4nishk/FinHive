"""One process of `test_fresh_ledger_race.py` (review N1, decision Q157): its own interpreter,
a data folder with NO ledger yet. It waits at the gate, then runs the desktop's first two
start-up steps (`DatabaseSession.initialize`, then `Container.upgrade_ledger`) and prints one
JSON line: `{"ok": true}` or the error TYPE only.

Not a test (the leading underscore keeps pytest from collecting it).
usage: python _fresh_ledger_child.py <db file> <ready file> <go file>
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

db, ready, go = (Path(a) for a in sys.argv[1:4])
ready.write_text("ready")
while not go.exists():  # every process leaves the gate together
    time.sleep(0.001)
try:
    DatabaseSession.initialize(db)
    container = Container()
    try:
        container.upgrade_ledger()
    finally:
        container.shutdown()
except Exception as exc:  # noqa: BLE001 - report the type only (rule 9)
    print(json.dumps({"ok": False, "error": type(exc).__name__}))
    sys.exit(1)
print(json.dumps({"ok": True}))
