"""The key check on a server ledger, and the hosted key from the environment (STACK-FIX item 2).

Lane PG review S2: on Postgres the start-up key check only opened files, so a wrong or new master
key was accepted beside encrypted rows. The same check now reads through the engine, on SQLite
and on Postgres alike (`in_memory_engine` is whichever the run uses). In hosted mode, and for any
server ledger, no key is ever made: the key must come from the environment. The desktop's
key-file path is unchanged.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from loan_manager.infrastructure.security.key_provider import (
    KeyConfigurationError,
    load_or_create_keys,
)
from loan_manager.infrastructure.seed.demo_fixture import DEMO_SECURITIES, FIXTURE_TODAY
from loan_manager.infrastructure.seed.demo_seed import seed
from sqlalchemy.orm import sessionmaker

# The suite's own key (tests/conftest.py: version 1, 32 bytes of 0x42) encrypts what `seed` writes.
SUITES_KEY = base64.b64encode(b"\x42" * 32).decode()
OTHER_KEY = base64.b64encode(b"\x43" * 32).decode()


def _env(master: str, **extra: str) -> dict[str, str]:
    return {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": master, **extra}


@pytest.fixture
def ledger_with_ciphertext(in_memory_engine):
    """The shared engine (SQLite, or Postgres in a Postgres run) holding encrypted securities."""
    factory = sessionmaker(bind=in_memory_engine, expire_on_commit=False)
    assert seed(factory, today=FIXTURE_TODAY, securities=DEMO_SECURITIES[:2]) == 2
    return in_memory_engine


def test_a_wrong_master_key_does_not_read_the_ledgers_encrypted_rows(
    ledger_with_ciphertext, tmp_path: Path
) -> None:
    with pytest.raises(KeyConfigurationError, match="cannot read"):
        load_or_create_keys(
            _env(OTHER_KEY), tmp_path / "key", db_paths=[], engine=ledger_with_ciphertext
        )


def test_the_right_master_key_starts_beside_the_encrypted_rows(
    ledger_with_ciphertext, tmp_path: Path
) -> None:
    ring = load_or_create_keys(
        _env(SUITES_KEY), tmp_path / "key", db_paths=[], engine=ledger_with_ciphertext
    )
    assert ring.current_version == 1


def test_an_empty_ledger_accepts_any_key(in_memory_engine, tmp_path: Path) -> None:
    ring = load_or_create_keys(
        _env(OTHER_KEY), tmp_path / "key", db_paths=[], engine=in_memory_engine
    )
    assert ring.current_version == 1


def test_the_refusal_names_no_key_value_and_no_row(ledger_with_ciphertext, tmp_path: Path) -> None:
    with pytest.raises(KeyConfigurationError) as refused:
        load_or_create_keys(
            _env(OTHER_KEY), tmp_path / "key", db_paths=[], engine=ledger_with_ciphertext
        )
    assert OTHER_KEY not in str(refused.value) and SUITES_KEY not in str(refused.value)


# ---- hosted mode: the key comes from the environment, and none is ever made ----------------


def test_hosted_mode_without_a_key_in_the_environment_refuses_and_makes_no_key(
    tmp_path: Path,
) -> None:
    key_file = tmp_path / "enc" / "master_key.key"
    with pytest.raises(KeyConfigurationError, match="FINHIVE_MASTER_KEY_V"):
        load_or_create_keys({"FINHIVE_HOSTED": "1"}, key_file, db_paths=[])
    assert not key_file.exists()
    assert not key_file.parent.exists()


def test_hosted_mode_ignores_a_key_file_and_wants_the_environment(tmp_path: Path) -> None:
    key_file = tmp_path / "master_key.key"
    load_or_create_keys({}, key_file, db_paths=[])  # the desktop path makes the file
    assert key_file.exists()
    with pytest.raises(KeyConfigurationError, match="FINHIVE_MASTER_KEY_V"):
        load_or_create_keys({"FINHIVE_HOSTED": "1"}, key_file, db_paths=[])


def test_hosted_mode_with_the_key_in_the_environment_starts(tmp_path: Path) -> None:
    ring = load_or_create_keys(
        _env(SUITES_KEY, FINHIVE_HOSTED="1"), tmp_path / "key", db_paths=[]
    )
    assert ring.current_version == 1
    assert not (tmp_path / "key").exists()


def test_a_server_ledger_never_gets_a_made_key_even_outside_hosted_mode(
    in_memory_engine, tmp_path: Path
) -> None:
    """The seeder run from a laptop is not hosted, but a key made there would sit beside a
    ledger the hosted service must read."""
    key_file = tmp_path / "master_key.key"
    with pytest.raises(KeyConfigurationError, match="FINHIVE_MASTER_KEY_V"):
        load_or_create_keys({}, key_file, db_paths=[], engine=in_memory_engine, server=True)
    assert not key_file.exists()


def test_the_desktop_still_makes_its_key_file_on_first_launch(tmp_path: Path, capsys) -> None:
    key_file = tmp_path / "enc" / "master_key.key"
    ring = load_or_create_keys({}, key_file, db_paths=[])
    assert key_file.exists() and ring.current_version == 1
    again = load_or_create_keys({}, key_file, db_paths=[])  # reused on the next launch
    assert again.key_data(1) == ring.key_data(1)


# ---- C2 review S1: no key is minted beside a server ledger, hosted or not ------------------


class _ServerEngine:
    """Stands in for a Postgres engine: the refusal must come before the engine is touched."""

    dialect = type("Dialect", (), {"name": "postgresql"})()

    def connect(self):  # pragma: no cover - the refusal must come first
        raise AssertionError("the engine was consulted before the key was refused")


def test_a_server_engine_with_no_key_anywhere_refuses_and_makes_no_key_file(
    tmp_path: Path,
) -> None:
    """The owner looks at the demo from a laptop: `FINHIVE_DATABASE_URL` set, no master key in the
    environment, no key file in the data folder, and not hosted. A key minted there would sit
    beside ciphertext it cannot read (review `keymint.py`: minted, engine consulted 0 times)."""
    key_file = tmp_path / "enc" / "master_key.key"
    with pytest.raises(KeyConfigurationError, match="FINHIVE_MASTER_KEY_V"):
        load_or_create_keys({}, key_file, db_paths=[], engine=_ServerEngine())
    assert not key_file.exists()
    assert not key_file.parent.exists()


def test_a_server_ledger_holding_ciphertext_refuses_a_missing_key_and_makes_no_file(
    ledger_with_ciphertext, tmp_path: Path
) -> None:
    if ledger_with_ciphertext.dialect.name == "sqlite":
        pytest.skip("a file ledger: the desktop path, covered below (runs on the Postgres run)")
    key_file = tmp_path / "master_key.key"
    with pytest.raises(KeyConfigurationError, match="FINHIVE_MASTER_KEY_V"):
        load_or_create_keys({}, key_file, db_paths=[], engine=ledger_with_ciphertext)
    assert not key_file.exists()


def test_a_sqlite_engine_keeps_the_desktop_key_file_path(
    in_memory_engine, tmp_path: Path, capsys
) -> None:
    if in_memory_engine.dialect.name != "sqlite":
        pytest.skip("a server ledger: covered above (runs on the SQLite run)")
    key_file = tmp_path / "enc" / "master_key.key"
    ring = load_or_create_keys({}, key_file, db_paths=[], engine=in_memory_engine)
    assert key_file.exists() and ring.current_version == 1


# ---- C2 review N1: an older ledger is read for what it has, not what the model has ----------


def test_a_ledger_missing_a_sealed_column_the_model_has_still_gets_the_key_check(
    ledger_with_ciphertext, tmp_path: Path
) -> None:
    """Migration 0006 added `agent_turns.feedback_note_ct`. A ledger from before it made the
    check's SELECT fail with `UndefinedColumn`, a raw driver error, instead of the key check."""
    with ledger_with_ciphertext.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE agent_turns DROP COLUMN feedback_note_ct")
    ring = load_or_create_keys(
        _env(SUITES_KEY), tmp_path / "key", db_paths=[], engine=ledger_with_ciphertext
    )
    assert ring.current_version == 1
    with pytest.raises(KeyConfigurationError, match="cannot read"):  # and it still checks
        load_or_create_keys(
            _env(OTHER_KEY), tmp_path / "key", db_paths=[], engine=ledger_with_ciphertext
        )
