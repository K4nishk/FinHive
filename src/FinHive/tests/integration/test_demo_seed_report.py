"""The demo seed leaves one Pending report with a borrower on 3 to 5 rows (Q196 item 4), so the
per-borrower Total shows in the demo. Same ledger, same report, for the SQLite file seeder; the
server seeder's twin is in `test_hosted_on_postgres.py`.
"""

from __future__ import annotations

import base64
from collections import Counter
from pathlib import Path

from finhive_app.domain.value_objects.status import ReportStatus
from finhive_app.infrastructure.database.session import create_sqlite_engine
from finhive_app.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from finhive_app.infrastructure.seed import demo_seed
from finhive_app.infrastructure.seed.demo_fixture import DEMO_DEPOSITS
from sqlalchemy.orm import sessionmaker


def _key_env(monkeypatch) -> None:
    key = base64.b64encode(bytes([1]) * 32).decode()  # a generated test key, never a real one
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", key)


def pending_reports(session_factory):
    session = session_factory()
    try:
        return SqlAlchemyUnitOfWork(session).reports.get_all_pending()
    finally:
        session.close()


def test_the_file_seeder_leaves_a_pending_report_with_a_borrower_on_3_to_5_rows(
    tmp_path: Path, monkeypatch
) -> None:
    _key_env(monkeypatch)
    db_path = tmp_path / "demo.db"
    assert demo_seed.main(["--db", str(db_path)]) == 0

    engine = create_sqlite_engine(db_path)
    try:
        reports = pending_reports(sessionmaker(bind=engine, expire_on_commit=False))
        assert [r.status for r in reports] == [ReportStatus.PENDING]
        rows_per_borrower = Counter(rec.borrower_name for rec in reports[0].records)
        assert any(3 <= n <= 5 for n in rows_per_borrower.values()), rows_per_borrower
    finally:
        engine.dispose()


def test_the_demo_report_borrower_is_plainly_demo_data(tmp_path: Path, monkeypatch) -> None:
    _key_env(monkeypatch)
    db_path = tmp_path / "demo.db"
    assert demo_seed.main(["--db", str(db_path)]) == 0

    engine = create_sqlite_engine(db_path)
    try:
        reports = pending_reports(sessionmaker(bind=engine, expire_on_commit=False))
        assert reports, "the demo seed left no Pending report"
        report = reports[0]
        busiest, _ = Counter(rec.borrower_name for rec in report.records).most_common(1)[0]
        assert busiest.startswith("demo ")
    finally:
        engine.dispose()


def test_the_demo_ledger_holds_sample_deposits(tmp_path: Path, monkeypatch) -> None:
    """Deposits is a main screen, so a demo must not open it empty."""
    _key_env(monkeypatch)
    db_path = tmp_path / "demo.db"
    assert demo_seed.main(["--db", str(db_path)]) == 0

    engine = create_sqlite_engine(db_path)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        uow = SqlAlchemyUnitOfWork(session)
        deposits = uow.deposits.get_all_active()
        securities = uow.securities.get_all_active()
        assert len(deposits) == len(DEMO_DEPOSITS) >= 4
        assert all(str(d.reference_id).startswith("D") for d in deposits)
        assert not [d for d in deposits if str(d.reference_id).startswith("D2026_12")]

        def five(row):
            names = (row.borrower_name, row.depositor_name)
            return (*names, int(row.amount), row.giving_date, row.due_date)

        twins = {five(d) for d in deposits} & {five(s) for s in securities}
        assert len(twins) == 1  # so the "Also in Securities" mark shows
        # The Windows playbook asks about this group: it must stay in Securities only.
        assert "sharma group" not in {d.borrower_group for d in deposits}
        assert len(securities) == 30
    finally:
        session.close()
        engine.dispose()
