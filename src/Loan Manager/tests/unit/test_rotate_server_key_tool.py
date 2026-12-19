"""The server key rotation command's refusals (lane KEYROT item 1, H-Q31).

`python -m loan_manager.tools.rotate_server_key` re-encrypts a server ledger under the new key.
Every refusal here happens BEFORE the database is opened, so none of these tests needs a server:
the engine factory is replaced by a spy, and the URL points at a port nobody listens on. The run
on Postgres itself is in tests/integration/test_rotate_server_key_on_postgres.py.
"""

from __future__ import annotations

import base64

import pytest
from loan_manager import config
from loan_manager.infrastructure.database import database_url
from loan_manager.tools import rotate_server_key

UNREACHABLE = "postgresql://leaky_user:leaky_pw@127.0.0.1:47111/leaky_db?connect_timeout=2"
OLD = base64.b64encode(b"\x41" * 32).decode()
NEW = base64.b64encode(b"\x42" * 32).decode()
LEAKS = ("leaky_user", "leaky_pw", "leaky_db", "127.0.0.1", OLD, NEW)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every call that would open a database is recorded and refused."""
    calls: list[int] = []

    def spy(url):
        calls.append(1)
        raise AssertionError("the command opened a database it should have refused first")

    monkeypatch.setattr(database_url, "create_database_engine", spy)
    return calls


def _env(**keys: str) -> dict[str, str]:
    return {config.DATABASE_URL_ENV: UNREACHABLE, **keys}


def _both_keys(version: str = "2") -> dict[str, str]:
    return _env(
        FINHIVE_KEY_VERSION=version, FINHIVE_MASTER_KEY_V1=OLD, FINHIVE_MASTER_KEY_V2=NEW
    )


def _run(env: dict[str, str], *flags: str) -> int:
    return rotate_server_key.main(list(flags), env=env)


def _refused(code: int, capsys, opened: list[int], sentence: str) -> None:
    out = capsys.readouterr()
    assert code == 1
    assert sentence in out.err
    assert out.out == ""
    assert opened == []
    for secret in LEAKS:
        assert secret not in out.err


def test_a_sqlite_ledger_is_refused_and_pointed_to_account_settings(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys, opened
) -> None:
    ledger = tmp_path / "loans.db"
    monkeypatch.setattr(config, "DB_PATH", ledger)
    keys = {"FINHIVE_KEY_VERSION": "2", "FINHIVE_MASTER_KEY_V1": OLD, "FINHIVE_MASTER_KEY_V2": NEW}
    code = _run(keys, "--backup-confirmed")
    _refused(code, capsys, opened, "Account settings")
    assert not ledger.exists()  # nothing was created


def test_a_server_database_without_the_backup_flag_is_refused(capsys, opened) -> None:
    _refused(_run(_both_keys()), capsys, opened, "--backup-confirmed")


def test_the_old_key_missing_is_refused(capsys, opened) -> None:
    only_new = _env(FINHIVE_KEY_VERSION="2", FINHIVE_MASTER_KEY_V2=NEW)
    _refused(_run(only_new, "--backup-confirmed"), capsys, opened, "Map the old key")


def test_a_current_version_that_is_not_the_newest_key_is_refused(capsys, opened) -> None:
    _refused(
        _run(_both_keys(version="1"), "--backup-confirmed"),
        capsys,
        opened,
        "does not name the newest key",
    )


@pytest.mark.parametrize(
    "keys",
    [
        {},  # no key at all
        {"FINHIVE_MASTER_KEY_V1": OLD, "FINHIVE_MASTER_KEY_V2": NEW},  # no version
        {"FINHIVE_KEY_VERSION": "2", "FINHIVE_MASTER_KEY_V1": OLD, "FINHIVE_MASTER_KEY_V2": "x"},
    ],
)
def test_keys_that_do_not_load_are_refused_with_one_fixed_sentence(
    keys, capsys, opened
) -> None:
    _refused(_run(_env(**keys), "--backup-confirmed"), capsys, opened, "keys in the environment")


def test_an_unreachable_server_gets_the_plain_sentence_and_leaks_nothing(capsys) -> None:
    code = _run(_both_keys(), "--backup-confirmed")
    out = capsys.readouterr()
    assert code == 1 and out.out == ""
    assert "Nothing was changed" in out.err
    for secret in LEAKS:
        assert secret not in out.err


class _Engine:
    dialect = None

    def dispose(self) -> None:
        pass


def _after_the_commit(monkeypatch: pytest.MonkeyPatch, *, record) -> None:
    """The ledger opens, the re-encryption "commits" (7 rows) and the date record is `record`."""
    from contextlib import nullcontext

    from loan_manager.infrastructure import alembic_migrations
    from loan_manager.infrastructure.security import hosted_key_state, key_rotation

    monkeypatch.setattr(database_url, "create_database_engine", lambda url: _Engine())
    monkeypatch.setattr(alembic_migrations, "ledger_upgrade_lock", lambda engine: nullcontext())
    monkeypatch.setattr(key_rotation, "reencrypt", lambda engine, ring: 7)
    monkeypatch.setattr(hosted_key_state, "record_rotation", record)


def test_a_failed_date_record_after_the_commit_never_says_nothing_was_changed(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """C3 N4: the catch-all said "Nothing was changed" when only the date write failed, after
    the re-encryption had committed. The owner could then unmap the key that still mattered."""

    def refuse(*args, **kwargs):
        raise RuntimeError("leaky_user@127.0.0.1 refused")

    _after_the_commit(monkeypatch, record=refuse)
    code = _run(_both_keys(), "--backup-confirmed")
    out = capsys.readouterr()
    assert code == 1
    assert "7 rows re-encrypted under key version 2" in out.out
    assert "Nothing was changed" not in out.err and "Nothing was changed" not in out.out
    assert "rows were re-encrypted" in out.err and "RuntimeError" in out.err
    assert "run this command again" in out.err.lower()
    for secret in LEAKS:
        assert secret not in out.err + out.out


def test_a_run_whose_date_is_recorded_prints_the_count_and_the_due_date(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _after_the_commit(monkeypatch, record=lambda engine, **kwargs: True)
    assert _run(_both_keys(), "--backup-confirmed") == 0
    out = capsys.readouterr()
    assert out.out.splitlines()[0] == "7 rows re-encrypted under key version 2"
    assert out.out.splitlines()[1].startswith("next rotation due ")
    assert out.err == ""
