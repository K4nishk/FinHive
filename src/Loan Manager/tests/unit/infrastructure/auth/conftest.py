import pytest
from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
from loan_manager.infrastructure.database.session import create_sqlite_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def ledger_sessions(tmp_path):
    """A session factory on a throwaway ledger with the Alembic revisions applied."""
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    upgrade_to_head(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()
