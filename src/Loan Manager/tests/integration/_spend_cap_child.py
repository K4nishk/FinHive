"""One process of `test_spend_cap_two_processes.py`: its own interpreter, its own
engine, the same ledger file. Reserves 0.01 at a time until the cap refuses it,
and prints how many reservations it was granted.

Not a test (the leading underscore keeps pytest from collecting it).
usage: python _spend_cap_child.py <db file> <ready file> <go file>
"""
from __future__ import annotations

import json
import sys
import time
from decimal import Decimal
from pathlib import Path

from loan_manager.application.agent.llm_router import (
    SpendCapReachedError,
    SpendLedgerUnavailableError,
)
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from sqlalchemy.orm import sessionmaker

db, ready, go = (Path(a) for a in sys.argv[1:4])
engine = create_sqlite_engine(db)
meter = SqlAlchemySpendMeter(sessionmaker(bind=engine, expire_on_commit=False))
meter.month_to_date_usd()  # open the connection and warm the engine before the start signal
ready.write_text("ready")
while not go.exists():  # both processes leave the gate together
    time.sleep(0.001)

granted = errors = 0
for _ in range(200):
    try:
        meter.reserve(f"child-{db.stem}-{ready.stem}", Decimal("0.01"), Decimal("5"))
        granted += 1
    except SpendCapReachedError:
        break
    except SpendLedgerUnavailableError:
        errors += 1
print(json.dumps({"granted": granted, "errors": errors}))
