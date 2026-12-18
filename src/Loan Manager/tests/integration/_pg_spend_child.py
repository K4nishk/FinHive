"""One process of `test_spend_meter_on_postgres.py`: its own interpreter, its own engine, the
same Postgres database (T5). Reserves one call at a time (a tiny estimate, so the MONTHLY cap is
never what stops it) until the DAILY cap refuses it, and prints how many it was granted and what
the database counted when it started.

Not a test (the leading underscore keeps pytest from collecting it).
usage: python _pg_spend_child.py <ready file or -> <go file or -> <daily cap> <max calls>
The database URL comes from FINHIVE_DATABASE_URL.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from loan_manager import config
from loan_manager.application.agent.llm_router import (
    DailyCapReachedError,
    SpendCapReachedError,
    SpendLedgerUnavailableError,
)
from loan_manager.infrastructure.database.database_url import (
    create_database_engine,
    resolve_database_url,
)
from loan_manager.infrastructure.llm.spend_store import DatabaseSpendMeter

ready_arg, go_arg, daily_cap, most = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
engine = create_database_engine(resolve_database_url(sqlite_path=Path(config.DB_PATH)))
meter = DatabaseSpendMeter(
    lambda: "sk-test-key-for-postgres-meter",
    engine,
    now=lambda: datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc),
)
counted_at_start = meter.calls_today(strict=True)
if ready_arg != "-":
    Path(ready_arg).write_text("ready")
    while not Path(go_arg).exists():  # both processes leave the gate together
        time.sleep(0.001)

granted = errors = monthly = 0
for _ in range(most):
    try:
        meter.reserve("child", Decimal("0.0001"), Decimal("5"), daily_cap=daily_cap)
        granted += 1
    except DailyCapReachedError:
        break
    except SpendCapReachedError:
        monthly += 1
        break
    except SpendLedgerUnavailableError:
        errors += 1
print(
    json.dumps(
        {
            "granted": granted,
            "errors": errors,
            "monthly": monthly,
            "counted_at_start": counted_at_start,
        }
    )
)
engine.dispose()
