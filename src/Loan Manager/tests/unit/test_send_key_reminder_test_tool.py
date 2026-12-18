"""Lane KEYDUE item 5 (Q199): `python -m loan_manager.tools.send_key_reminder_test` refusals.

Every refusal happens BEFORE the database is opened, so none of these tests needs a server: the
engine factory is a spy and the URL points at a port nobody listens on. The run against Postgres
is in tests/integration/test_send_key_reminder_test_on_postgres.py. No mail is sent.
"""

from __future__ import annotations

import base64

import pytest
from loan_manager import config
from loan_manager.infrastructure.database import database_url
from loan_manager.tools import send_key_reminder_test as tool

UNREACHABLE = "postgresql://leaky_user:leaky_pw@127.0.0.1:47111/leaky_db?connect_timeout=2"
KEY = base64.b64encode(b"\x61" * 32).decode()
PASSWORD = "abcd efgh ijkl mnop"  # noqa: S105 - made up
LEAKS = ("leaky_user", "leaky_pw", "leaky_db", "127.0.0.1", KEY, PASSWORD)


class Boom:
    def send(self, recipients, subject, body):
        raise AssertionError("a refused run must send nothing")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def spy(url):
        calls.append(1)
        raise AssertionError("the command opened a database it should have refused first")

    monkeypatch.setattr(database_url, "create_database_engine", spy)
    return calls


def _env(**over: str) -> dict[str, str]:
    base = {
        config.HOSTED_ENV: "1",
        config.DATABASE_URL_ENV: UNREACHABLE,
        config.SMTP_FROM_ENV: "finhive.sender@gmail.com",
        config.SMTP_PASSWORD_ENV: PASSWORD,
        "FINHIVE_KEY_VERSION": "1",
        "FINHIVE_MASTER_KEY_V1": KEY,
    }
    base.update(over)
    return {k: v for k, v in base.items() if v != "<unset>"}


def _refused(code: int, capsys, opened, sentence: str) -> None:
    out = capsys.readouterr()
    assert code == 1
    assert sentence in out.err
    assert out.out == ""
    assert opened == []
    for secret in LEAKS:
        assert secret not in out.err


def test_a_service_that_is_not_hosted_is_refused(capsys, opened) -> None:
    code = tool.main([], env=_env(**{config.HOSTED_ENV: "<unset>"}), sender=Boom())
    _refused(code, capsys, opened, "hosted service")


def test_a_sqlite_ledger_is_refused(capsys, opened, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "loans.db")
    code = tool.main([], env=_env(**{config.DATABASE_URL_ENV: "<unset>"}), sender=Boom())
    _refused(code, capsys, opened, "SQLite")
    assert not (tmp_path / "loans.db").exists()


@pytest.mark.parametrize(
    "missing", [config.SMTP_PASSWORD_ENV, config.SMTP_FROM_ENV], ids=["no password", "no sender"]
)
def test_no_mail_password_is_refused_and_says_what_to_set(missing, capsys, opened) -> None:
    code = tool.main([], env=_env(**{missing: "<unset>"}))
    _refused(code, capsys, opened, "FINHIVE_SMTP_PASSWORD")


def test_an_unusable_master_key_is_refused_without_naming_it(capsys, opened) -> None:
    code = tool.main([], env=_env(FINHIVE_MASTER_KEY_V1="<unset>"), sender=Boom())
    _refused(code, capsys, opened, "master key")


def test_it_takes_no_arguments(capsys, opened) -> None:
    assert tool.main(["--to", "a@example.org"], env=_env(), sender=Boom()) == 2
    assert opened == []
    assert "a@example.org" not in capsys.readouterr().err
