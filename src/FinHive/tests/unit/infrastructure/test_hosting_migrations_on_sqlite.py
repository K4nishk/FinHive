"""0013 (row-level security) and 0014 (the spend table on a server) on SQLite (lane HFIX2).

Both are Postgres-only: on SQLite the desktop's ledger gains no table and no change, only the
revision stamp. The Postgres side is proved in `tests/integration/test_rls_on_postgres.py` and
`test_spend_meter_on_postgres.py`.
"""

from __future__ import annotations

from alembic.config import Config
from alembic.script import ScriptDirectory
from finhive_app.infrastructure.alembic_migrations import (
    SCRIPT_LOCATION,
    downgrade_to,
    upgrade_to,
    upgrade_to_head,
)
from finhive_app.infrastructure.database.models import Base
from finhive_app.infrastructure.database.session import (
    RENAMED_TABLES,
    configure_sqlite_transactions,
)
from sqlalchemy import create_engine, inspect

R0012 = "0012_report_record_original_rates"
R0013 = "0013_row_level_security"
R0014 = "0014_spend_ledger_on_server"
R0015 = "0015_hosted_key_state"
R0016 = "0016_ask_usage"
HEAD = "0024_security_record"
RENAMED_BACK = {new: old for old, new in RENAMED_TABLES.items()}


def _engine(tmp_path):
    engine = configure_sqlite_transactions(create_engine(f"sqlite:///{tmp_path / 'ledger.db'}"))
    Base.metadata.create_all(engine)
    return engine


def _tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def test_the_chain_is_linear_from_0012_to_0016() -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == [HEAD]
    assert script.get_revision(R0016).down_revision == R0015
    assert script.get_revision(R0015).down_revision == R0014
    assert script.get_revision(R0014).down_revision == R0013
    assert script.get_revision(R0013).down_revision == R0012


def test_on_sqlite_0013_to_0016_change_nothing_but_the_revision(tmp_path) -> None:
    engine = _engine(tmp_path)
    try:
        upgrade_to(engine, R0012)
        before = _tables(engine)
        upgrade_to_head(engine)
        assert _tables(engine) == before  # no spend_ledger, no schema: the desktop keeps its file
        assert "spend_ledger" not in _tables(engine)
        assert "hosted_key_state" not in _tables(engine)  # 0015: a server ledger only
        assert "ask_usage" not in _tables(engine)  # 0016: a server ledger only
    finally:
        engine.dispose()


def test_on_sqlite_the_hosting_pair_goes_down_and_up_again(tmp_path) -> None:
    engine = _engine(tmp_path)
    try:
        upgrade_to_head(engine)
        before = _tables(engine)
        downgrade_to(engine, R0012)
        old = {RENAMED_BACK.get(name, name) for name in before}  # 0018 goes down too, and 0017:
        assert _tables(engine) == old - {
            "deposits", "deposit_meta", "person_pans", "pan_events",  # 0020 goes down as well
            "report_setups", "security_events", "app_secrets",  # and 0023 and 0024
        }
        upgrade_to_head(engine)
        assert _tables(engine) == before
    finally:
        engine.dispose()
