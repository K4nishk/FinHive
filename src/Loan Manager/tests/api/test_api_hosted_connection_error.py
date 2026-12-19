"""A failed database connection at start-up is one plain sentence (STACK-FIX item 3, PG review S3).

The server database's address, user and password must not reach a log line, an error body or the
terminal: psycopg's own message carries the host and the user name. The URL below points at a
loopback port nobody listens on, so no server is needed and the connection is refused at once.
"""

from __future__ import annotations

import base64
import logging

import loan_manager.hosted_service as hosted_service
import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import lifecycle
from loan_manager.api.app import create_app
from loan_manager.api.lifecycle import StartupError

LEAKY = ("leaky_user", "leaky_password", "leaky_db", "127.0.0.1", "47110")
UNREACHABLE = "postgresql://leaky_user:leaky_password@127.0.0.1:47110/leaky_db?connect_timeout=2"


@pytest.fixture
def hosted_on_a_closed_port(monkeypatch):
    monkeypatch.setenv(config.DATABASE_URL_ENV, UNREACHABLE)
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
    monkeypatch.setenv(config.PROXY_KEY_ENV, "k" * 20)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(b"\x42" * 32).decode())
    monkeypatch.delenv(config.GO_LIVE_ENV, raising=False)


def test_the_api_refuses_with_one_plain_sentence_that_names_no_host_user_or_password(
    hosted_on_a_closed_port, caplog
):
    with caplog.at_level(logging.DEBUG), pytest.raises(StartupError) as refused:
        TestClient(create_app()).__enter__()
    assert str(refused.value) == lifecycle.LEDGER_NOT_OPENED_STEP
    seen = str(refused.value) + caplog.text
    for secret in LEAKY:
        assert secret not in seen
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_the_hosted_service_prints_that_sentence_and_exits_1(hosted_on_a_closed_port, capsys):
    assert hosted_service.main([], run=lambda app, port: None) == 1
    out = capsys.readouterr()
    assert lifecycle.LEDGER_NOT_OPENED_STEP in out.err
    for secret in LEAKY:
        assert secret not in out.err + out.out
