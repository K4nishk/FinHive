"""GET /api/portfolio/summary and the extended GET /api/admin/health (lane R3, KCH-119).

The real Container on a throwaway ledger seeded with the demo securities, driven through TestClient.
"""

from __future__ import annotations

import json
import logging
import secrets
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import API_VERSION, create_app, service_routers
from finhive_app.application.agent.tools.read_portfolio import GetPortfolioSummaryTool
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.application.use_cases.portfolio.get_portfolio_summary import (
    GetPortfolioSummary,
)
from finhive_app.application.use_cases.securities.get_securities import GetAllSecurities
from finhive_app.container import Container
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.seed import demo_seed
from finhive_app.infrastructure.seed.demo_fixture import DEMO_SECURITIES, FIXTURE_TODAY

EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    demo_seed.seed(DatabaseSession.get_session, today=FIXTURE_TODAY)
    container = Container()
    container.clock = FixedClock(FIXTURE_TODAY)
    provider = container.identity_provider()
    passwords = {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        uid = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(uid, "org-1", "Org", role, True))
    client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s = SimpleNamespace(container=container, client=client)
    s.auth = lambda role: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    yield s
    container.shutdown()


@pytest.mark.parametrize("role", list(Role))
def test_every_role_reads_the_summary_and_it_equals_the_use_case(stack, role):
    got = stack.client.get("/api/portfolio/summary", headers=stack.auth(role))
    assert got.status_code == 200
    expected = GetPortfolioSummary(stack.container.get_uow, stack.container.clock).execute()
    assert got.json() == json.loads(
        json.dumps(expected.model_dump(mode="json"))
    )


def test_no_token_is_401(stack):
    got = stack.client.get("/api/portfolio/summary")
    assert got.status_code == 401 and got.json()["code"] == "invalid_token"


def test_the_summary_matches_the_agents_get_portfolio_summary_tool_on_the_demo_ledger(stack):
    clock = FixedClock(FIXTURE_TODAY)
    tool = GetPortfolioSummaryTool(GetAllSecurities(stack.container.get_uow, clock), clock)
    result = tool.execute(SimpleNamespace(limit=5))
    body = stack.client.get("/api/portfolio/summary", headers=stack.auth(Role.VIEWER)).json()
    assert Decimal(body["total_outstanding"]) == Decimal(str(result["total_exposure"]))
    assert body["borrower_count"] == result["borrower_count"]
    assert Decimal(body["total_outstanding"]) > 0


def test_a_bad_period_is_a_422_that_does_not_echo_it(stack):
    got = stack.client.get(
        "/api/portfolio/summary?period=fortnight", headers=stack.auth(Role.OWNER)
    )
    assert got.status_code == 422
    assert "fortnight" not in got.text


def test_the_server_log_holds_no_name_group_or_amount(stack, caplog):
    with caplog.at_level(logging.DEBUG):
        stack.client.get("/api/portfolio/summary", headers=stack.auth(Role.OWNER))
        stack.client.get("/api/portfolio/summary?period=x", headers=stack.auth(Role.OWNER))
    total = str(
        GetPortfolioSummary(stack.container.get_uow, stack.container.clock)
        .execute()
        .total_outstanding
    )
    secrets_ = {v for d in DEMO_SECURITIES for v in (d.borrower_name, d.borrower_group)} | {total}
    log = caplog.text.lower()
    assert [s for s in secrets_ if s and s.lower() in log] == []


def test_the_summary_runs_one_read_of_the_securities(stack):
    from sqlalchemy import event

    stack.container.get_key_ring()  # the first use checks the key against a few rows, one time
    statements: list[str] = []
    engine = DatabaseSession.get_engine()

    def count(conn, cursor, statement, *a):
        if statement.lstrip().upper().startswith("SELECT") and " securities" in statement.lower():
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        stack.client.get("/api/portfolio/summary", headers=stack.auth(Role.OWNER))
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(statements) == 1


def test_health_reports_the_version_and_the_ledger_revision_without_sign_in(stack):
    from alembic.script import ScriptDirectory
    from finhive_app.infrastructure.alembic_migrations import (
        _config,
        upgrade_to_head,
    )

    upgrade_to_head(DatabaseSession.get_engine())
    with DatabaseSession.get_engine().connect() as conn:
        head = ScriptDirectory.from_config(_config(conn)).get_current_head()
    body = stack.client.get("/api/admin/health").json()
    assert body["status"] == "ok" and body["version"] == API_VERSION
    assert body["ledger_revision"] == head
    assert body["recovery_pending"] is False


def test_health_answers_with_no_revision_when_there_is_no_ledger():
    client = TestClient(create_app(SimpleNamespace()))
    saved = DatabaseSession._engine
    DatabaseSession._engine = None
    try:
        body = client.get("/api/admin/health").json()
    finally:
        DatabaseSession._engine = saved
    assert body["ledger_revision"] is None and body["status"] == "ok"
