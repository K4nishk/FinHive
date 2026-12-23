"""Lane W-ACCT (Q147): the start-up checks the key rotation, right after the ledger upgrade.

FinHive Web and the API (`lifecycle._prepare`) call `Container.rotate_key_at_start` once the
ledger is at head and before statuses are recomputed. It never raises, so a rotation that cannot
run never stops a start: the owner sees the banner on the web Account page.
"""

from __future__ import annotations

import pytest
from loan_manager.container import Container

from tests.unit.test_report_proposal_migration import _pre_kch242_db, _ring
from tests.unit.test_start_up_gate import _key_env, _point_db_at  # noqa: F401 (autouse key)


class _ReachedStep4(Exception):
    pass


@pytest.fixture
def order(monkeypatch):
    from loan_manager.application.use_cases.securities.recompute_statuses import (
        RecomputeAllStatuses,
    )

    seen: list[str] = []
    real_upgrade = Container.upgrade_ledger

    def upgrade(self):
        real_upgrade(self)
        seen.append("upgrade")

    def rotation(self):
        seen.append("rotation")
        return "nothing"

    def step4(self):
        seen.append("recompute")
        raise _ReachedStep4

    monkeypatch.setattr(Container, "upgrade_ledger", upgrade)
    monkeypatch.setattr(Container, "rotate_key_at_start", rotation)
    monkeypatch.setattr(RecomputeAllStatuses, "execute", step4)
    return seen


def _ledger(tmp_path, monkeypatch):
    from loan_manager.infrastructure.migrations.add_report_proposal_columns import migrate

    db_path = tmp_path / "loans.db"
    ring = _ring()
    _pre_kch242_db(db_path, ring)
    migrate(db_path, ring)
    _point_db_at(monkeypatch, db_path)


def test_the_web_start_checks_the_rotation_after_the_upgrade_and_before_step_4(
    tmp_path, monkeypatch, order
):
    import loan_manager.api.lifecycle as lifecycle
    from fastapi import FastAPI
    from loan_manager.infrastructure.database.session import DatabaseSession

    _ledger(tmp_path, monkeypatch)
    DatabaseSession.initialize()
    container = Container()
    try:
        with pytest.raises(lifecycle.StartupError):
            lifecycle._prepare(FastAPI(), container)
    finally:
        container.shutdown()
    assert order == ["upgrade", "rotation", "recompute"]


def test_a_start_up_rotation_check_that_raises_inside_never_stops_the_start(monkeypatch):
    """`rotate_key_at_start` itself catches a failure to load what it needs."""
    container = Container()

    def broken(self):
        raise RuntimeError("no engine")

    monkeypatch.setattr(Container, "_key_rotation_calls", broken)
    monkeypatch.setattr(Container, "get_key_ring", lambda self, also_protect=(): _ring())
    assert container.rotate_key_at_start() == "failed"
