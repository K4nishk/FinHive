"""The marker that says a ledger holds demo data (lane H-FIX1, H1 threat T12; decision H-Q1).

The demo seed writes it; the hosted service reads it at start-up and refuses a ledger without it
until the owner sets the go-live setting (`FINHIVE_GO_LIVE`, guide Part E). It is one row in
`loan_meta`, the table of per-month reference counters, under a key no `YYYY-MM` month can equal,
so it needs no migration, goes through the repository and travels with the ledger on SQLite or
Postgres alike. Nothing reads it as a month.
"""

from __future__ import annotations

from loan_manager.domain.repositories.loan_meta_repository import ILoanMetaRepository

DEMO_MARKER_KEY = "demo"


def mark_demo_ledger(loan_meta: ILoanMetaRepository) -> None:
    loan_meta.raise_last_order(DEMO_MARKER_KEY, 1)


def is_demo_ledger(loan_meta: ILoanMetaRepository) -> bool:
    return bool(loan_meta.get_last_order(DEMO_MARKER_KEY))
