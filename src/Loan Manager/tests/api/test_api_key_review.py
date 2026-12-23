"""The findings of the security review of lane KEY, as far as they show over the API.

Keys are made up; folders are under `tmp_path`.
"""

from __future__ import annotations

import base64
import json

from loan_manager import config
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.security import key_backup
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
