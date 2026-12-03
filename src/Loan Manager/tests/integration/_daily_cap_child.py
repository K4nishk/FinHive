"""One process of `test_daily_call_cap_two_processes.py`: its own interpreter, its own
engine, the same ledger file. Reserves one call at a time (a tiny estimate, so the
MONTHLY cap is never what stops it) until the DAILY cap refuses it, and prints how
many reservations it was granted.

Not a test (the leading underscore keeps pytest from collecting it).
usage: python _daily_cap_child.py <db file> <ready file> <go file> <daily cap>
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from loan_manager.application.agent.llm_router import (
    DailyCapReachedError,
    SpendCapReachedError,
    SpendLedgerUnavailableError,
)
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from sqlalchemy.orm import sessionmaker

db, ready, go = (Path(a) for a in sys.argv[1:4])
daily_cap = int(sys.argv[4])
engine = create_sqlite_engine(db)
# one fixed instant, so a run that straddles midnight IST cannot split the day in two
meter = SqlAlchemySpendMeter(
    sessionmaker(bind=engine, expire_on_commit=False),
    now=lambda: datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc),
)
meter.month_to_date_usd()  # open the connection and warm the engine before the start signal
ready.write_text("ready")
while not go.exists():  # both processes leave the gate together
    time.sleep(0.001)

granted = errors = monthly = 0
for _ in range(daily_cap * 3):
    try:
        meter.reserve(f"child-{ready.stem}", Decimal("0.0001"), Decimal("5"), daily_cap=daily_cap)
        granted += 1
    except DailyCapReachedError:
        break
    except SpendCapReachedError:
        monthly += 1
        break
    except SpendLedgerUnavailableError:
        errors += 1
print(json.dumps({"granted": granted, "errors": errors, "monthly": monthly}))
