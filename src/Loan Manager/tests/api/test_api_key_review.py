"""The findings of the security review of lane KEY, as far as they show over the API.

Keys are made up; folders are under `tmp_path`.
"""

from __future__ import annotations

import base64
import json

import pytest
from loan_manager import config
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.security import (
    key_backup,
    key_location,
    key_log,
    key_provider,
)
from loan_manager.infrastructure.security.key_provider import KeyConfigurationError
from loan_manager.infrastructure.security.key_store import FolderKeyStore

from tests.api import test_api_key_locked as _locked
from tests.unit.infrastructure.test_key_move import CHEAP, WORDS

claimed = _locked.claimed
drive = _locked.drive
_no_key_in_the_environment = _locked._no_key_in_the_environment
PAGE, _client, _gate = _locked.PAGE, _locked._client, _locked._gate
_move_the_key_away = _locked._move_the_key_away

THEIRS = {
    "FINHIVE_KEY_VERSION": "1",
    "FINHIVE_MASTER_KEY_V1": base64.b64encode(b"\x09" * 32).decode(),
}


def _restore(client, folder, values, **over):
    body = {
        "backup": key_backup.export_backup(values, WORDS, CHEAP),
        "words": WORDS,
        "folder": str(folder),
    } | over
    return client.post("/api/key/restore", headers=PAGE, json=body)


def _recorded() -> set[str]:
    return set(json.loads(config.key_location_file().read_text()).get("check", {}))


def test_an_empty_ledger_is_not_opened_with_somebody_elses_backup(tmp_path, claimed):
    DatabaseSession.initialize(config.DB_PATH)
    built = Container()
    built.get_key_ring()
    built.shutdown()
    _move_the_key_away(tmp_path / "pen" / "key")
    gate = _gate()  # the first good start records what the owner's key is
    gate.close()
    (tmp_path / "pen").rename(tmp_path / "away")
    gate = _gate()
    try:
        with _client(gate) as client:
            got = _restore(client, tmp_path / "theirs", THEIRS)

            assert (got.status_code, got.json()["code"]) == (400, "other_key")
            assert gate.locked and not (tmp_path / "theirs").exists()
    finally:
        gate.close()


def test_rotate_now_records_the_new_keys_check_value(drive, claimed):
    built = Container()
    try:
        built.get_key_ring()
        assert _recorded() == {"1"}

        assert built.rotate_key() == 2

        assert _recorded() == {"1", "2"}
        assert FolderKeyStore(drive.folder).read()["FINHIVE_KEY_VERSION"] == "2"
    finally:
        built.shutdown()


# ---- S2: a location file that went missing never means "make a new key" -----------------------


def _an_owner_who_moved_the_key(folder) -> None:
    DatabaseSession.initialize(config.DB_PATH)
    built = Container()
    built.get_key_ring()
    built.shutdown()
    _move_the_key_away(folder)
    key_log.record(config.KEY_FILE.parent, "set", 1)


def test_signs_of_a_move_without_the_location_file_lock_with_restore_offered(tmp_path, claimed):
    _an_owner_who_moved_the_key(tmp_path / "pen" / "key")
    text = key_backup.export_backup(
        FolderKeyStore(tmp_path / "pen" / "key").read(), WORDS, CHEAP
    )
    config.key_location_file().unlink()

    gate = _gate()
    try:
        assert gate.locked and not config.KEY_FILE.exists()
        with _client(gate) as client:
            assert client.get("/api/key/state").json()["reason"] == "location_unreadable"
            got = client.post(
                "/api/key/restore",
                headers=PAGE,
                json={"backup": text, "words": WORDS, "folder": str(tmp_path / "new" / "key")},
            )
            assert got.status_code == 200, got.text
            assert not gate.locked
    finally:
        gate.close()


def test_another_ledgers_start_makes_no_key_beside_an_encrypted_main_ledger(
    drive, tmp_path, monkeypatch
):
    config.key_location_file().unlink()
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "demo" / "demo.db")

    with pytest.raises(KeyConfigurationError):
        key_provider.load_or_create_keys(env={})

    assert not config.KEY_FILE.exists()


def test_saving_the_location_flushes_its_folder(tmp_path, monkeypatch):
    flushed = []
    monkeypatch.setattr(key_location, "_fsync_dir", flushed.append, raising=False)
    target = tmp_path / "data" / "key_location.json"

    key_location.save(target, key_location.KeyLocation("folder", str(tmp_path / "pen")))

    assert flushed == [target.parent]
