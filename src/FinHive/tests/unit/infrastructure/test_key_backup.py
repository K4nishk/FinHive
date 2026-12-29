"""Lane W-ACCT (Q142, Q143): the encrypted backup of the master key file.

The owner downloads one JSON file. It holds the key file's variables encrypted with AES-256-GCM
under a key derived by argon2id from a 6-word passphrase the app shows once. The header (format,
KDF settings, salt, nonce) is the GCM associated data, so a changed header does not open.
`restore` writes the key file from a backup on a machine that has lost it, and proves the key
reads the ledger. The restore command refuses while a FinHive is open.
"""

from __future__ import annotations

import base64
import json
from datetime import date
from pathlib import Path

import pytest
from finhive_app.infrastructure import single_instance
from finhive_app.infrastructure.auth import passphrase
from finhive_app.infrastructure.security import key_backup, key_provider
from finhive_app.infrastructure.security.key_provider import load_or_create_keys

FAST = {"time_cost": 1, "memory_kib": 8, "parallelism": 1}


@pytest.fixture
def key_file(tmp_path) -> Path:
    path = tmp_path / "data" / "encryption" / "master_key.key"
    load_or_create_keys(env={}, key_file=path, db_paths=[tmp_path / "none.db"])
    return path


def _vars(path: Path) -> dict[str, str]:
    return key_provider.read_key_file_vars(path)


def test_a_backup_opens_with_its_passphrase_and_gives_the_key_file_back(key_file):
    words = passphrase.generate_backup_passphrase()
    text = key_backup.export_backup(_vars(key_file), words, kdf=FAST)
    assert key_backup.open_backup(text, words) == _vars(key_file)


def test_the_real_kdf_settings_are_argon2id_with_64_mib(key_file):
    words = passphrase.generate_backup_passphrase()
    header = json.loads(key_backup.export_backup(_vars(key_file), words))
    assert header["format"] == key_backup.FORMAT
    assert header["kdf"] == {
        "name": "argon2id", "time_cost": 3, "memory_kib": 65536, "parallelism": 4,
        "salt": header["kdf"]["salt"],
    }
    assert header["cipher"] == "AES-256-GCM"


def test_the_file_holds_neither_a_key_nor_the_passphrase(key_file):
    words = passphrase.generate_backup_passphrase()
    text = key_backup.export_backup(_vars(key_file), words, kdf=FAST)
    for value in _vars(key_file).values():
        if len(value) > 4:
            assert value not in text
    doc = json.loads(text)
    kept = {str(v) for part in (doc, doc["kdf"]) for v in part.values()}
    # The values only: a word drawn at random can be a field's name, such as "name".
    assert not kept & {words, *words.split(passphrase.SEPARATOR)}
    assert "FINHIVE_MASTER" not in text


def test_a_wrong_passphrase_does_not_open(key_file):
    text = key_backup.export_backup(_vars(key_file), "a.b.c.d.e.f", kdf=FAST)
    with pytest.raises(key_backup.WrongPassphraseError):
        key_backup.open_backup(text, "a.b.c.d.e.g")


@pytest.mark.parametrize("field", ["salt", "time_cost"])
def test_a_changed_header_does_not_open(key_file, field):
    text = key_backup.export_backup(_vars(key_file), "a.b.c.d.e.f", kdf=FAST)
    doc = json.loads(text)
    if field == "salt":
        salt = bytearray(base64.b64decode(doc["kdf"]["salt"]))
        salt[0] ^= 1
        doc["kdf"]["salt"] = base64.b64encode(bytes(salt)).decode("ascii")
    else:
        doc["kdf"]["time_cost"] = 2
    with pytest.raises(key_backup.WrongPassphraseError):
        key_backup.open_backup(json.dumps(doc), "a.b.c.d.e.f")


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"format": "other"}'])
def test_a_file_that_is_not_a_key_backup_says_so(text):
    with pytest.raises(key_backup.NotAKeyBackupError):
        key_backup.open_backup(text, "a.b.c.d.e.f")


def test_the_passphrase_may_be_typed_with_spaces_and_capitals(key_file):
    words = "plank.ocean.t-shirt.tundra.lime.zebra"
    text = key_backup.export_backup(_vars(key_file), words, kdf=FAST)
    typed = "  Plank Ocean  T-Shirt tundra.LIME zebra "
    assert key_backup.open_backup(text, typed) == _vars(key_file)


def test_the_file_name_carries_the_date():
    assert key_backup.backup_filename(date(2026, 12, 15)) == "finhive-key-backup-2026-12-15.json"


# ---- restore --------------------------------------------------------------------------------


def _encrypted_ledger(tmp_path, key_file) -> Path:
    from finhive_app.infrastructure.database.models import Base
    from finhive_app.infrastructure.database.session import create_sqlite_engine
    from finhive_app.infrastructure.security.key_provider import set_active_key_ring

    from tests.unit.infrastructure.test_key_rotation import _write_rows

    db = tmp_path / "data" / "finhive.db"
    set_active_key_ring(load_or_create_keys(env={}, key_file=key_file, db_paths=[db]))
    engine = create_sqlite_engine(db)
    Base.metadata.create_all(engine)
    _write_rows(engine)
    engine.dispose()
    return db


def test_restore_writes_the_key_file_and_the_ledger_reads(tmp_path, key_file):
    db = _encrypted_ledger(tmp_path, key_file)
    text = key_backup.export_backup(_vars(key_file), "a.b.c.d.e.f", kdf=FAST)
    original = _vars(key_file)
    key_file.unlink()  # the computer lost it
    ring = key_backup.restore(text, "a.b.c.d.e.f", key_file=key_file, db_paths=[db])
    assert _vars(key_file) == original
    assert ring.current_version == int(original["FINHIVE_KEY_VERSION"])


def test_restore_refuses_when_a_key_file_is_already_there(tmp_path, key_file):
    text = key_backup.export_backup(_vars(key_file), "a.b.c.d.e.f", kdf=FAST)
    before = key_file.read_bytes()
    with pytest.raises(key_backup.KeyFileExistsError):
        key_backup.restore(text, "a.b.c.d.e.f", key_file=key_file, db_paths=[])
    assert key_file.read_bytes() == before


def test_restore_refuses_a_backup_of_another_ledgers_key(tmp_path, key_file):
    db = _encrypted_ledger(tmp_path, key_file)
    other = tmp_path / "other" / "master_key.key"
    load_or_create_keys(env={}, key_file=other, db_paths=[tmp_path / "none.db"])
    text = key_backup.export_backup(_vars(other), "a.b.c.d.e.f", kdf=FAST)
    key_file.unlink()
    with pytest.raises(key_provider.KeyConfigurationError):
        key_backup.restore(text, "a.b.c.d.e.f", key_file=key_file, db_paths=[db])
    assert not key_file.exists()


def test_the_restore_command_refuses_while_finhive_is_open(tmp_path, key_file, capsys, monkeypatch):
    text = key_backup.export_backup(_vars(key_file), "a.b.c.d.e.f", kdf=FAST)
    backup = tmp_path / "finhive-key-backup.json"
    backup.write_text(text, encoding="utf-8")
    key_file.unlink()
    data_dir = key_file.parent.parent
    held = single_instance.claim(data_dir)
    try:
        monkeypatch.setattr(key_backup, "_ask_passphrase", lambda: "a.b.c.d.e.f")
        code = key_backup.main(["restore", str(backup)], data_dir=data_dir, key_file=key_file)
    finally:
        held.release()
    assert code == 1
    assert "FinHive is already open" in capsys.readouterr().err
    assert not key_file.exists()


def test_the_restore_command_restores_when_nothing_is_open(tmp_path, key_file, capsys, monkeypatch):
    db = _encrypted_ledger(tmp_path, key_file)
    text = key_backup.export_backup(_vars(key_file), "a.b.c.d.e.f", kdf=FAST)
    backup = tmp_path / "finhive-key-backup.json"
    backup.write_text(text, encoding="utf-8")
    original = _vars(key_file)
    key_file.unlink()
    monkeypatch.setattr(key_backup, "_ask_passphrase", lambda: "a.b.c.d.e.f")
    code = key_backup.main(
        ["restore", str(backup)], data_dir=key_file.parent.parent, key_file=key_file, db_paths=[db]
    )
    assert code == 0, capsys.readouterr().err
    assert _vars(key_file) == original
    out = capsys.readouterr()
    assert "restored" in out.out.lower()
    for value in original.values():
        if len(value) > 4:
            assert value not in out.out + out.err


def _restore_with_a_key_that_does_not_read(tmp_path, key_file, monkeypatch, capsys, backup_dir):
    """The restore command with a key backup made BEFORE a rotation: the ledger is under a key
    the backup does not hold (Q183's case), so the key does not read this ledger."""
    db = _encrypted_ledger(tmp_path, key_file)
    other = tmp_path / "other" / "master_key.key"
    load_or_create_keys(env={}, key_file=other, db_paths=[tmp_path / "none.db"])
    backup = tmp_path / "finhive-key-backup.json"
    backup.write_text(key_backup.export_backup(_vars(other), "a.b.c.d.e.f", kdf=FAST), "utf-8")
    key_file.unlink()
    monkeypatch.setattr(key_backup, "_ask_passphrase", lambda: "a.b.c.d.e.f")
    capsys.readouterr()  # drop the set-up's own output (the new-key notice names its path)
    return key_backup.main(
        ["restore", str(backup)],
        data_dir=key_file.parent.parent,
        key_file=key_file,
        db_paths=[db],
        backup_dir=backup_dir,
    )


def test_a_key_that_does_not_read_the_ledger_points_to_the_newest_before_rotation_backup(
    tmp_path, key_file, capsys, monkeypatch
):
    """Q183 (review Q-B): after an automatic rotation the off-site key backup holds only the
    old key. The restore command names the newest ledger backup made before a rotation, which
    that key does read."""
    backups = tmp_path / "data" / "backups"
    backups.mkdir(parents=True)
    for name in (
        "before-key-rotation-20261201_100000.db",
        "before-key-rotation-20261210_090000.db",
        "securities_backup_20261214_080000.db",
    ):
        (backups / name).write_bytes(b"")
    code = _restore_with_a_key_that_does_not_read(
        tmp_path, key_file, monkeypatch, capsys, backups
    )
    err = capsys.readouterr().err
    assert code == 1
    assert "does not read this ledger" in err
    assert "before-key-rotation-20261210_090000.db" in err
    assert "20261201" not in err and "securities_backup" not in err
    assert str(tmp_path) not in err  # the file name only, never a path
    assert not key_file.exists()


def test_with_no_before_rotation_backup_the_message_suggests_none(
    tmp_path, key_file, capsys, monkeypatch
):
    backups = tmp_path / "data" / "backups"
    backups.mkdir(parents=True)
    code = _restore_with_a_key_that_does_not_read(
        tmp_path, key_file, monkeypatch, capsys, backups
    )
    err = capsys.readouterr().err
    assert code == 1
    assert "does not read this ledger" in err
    assert "before-key-rotation" not in err


def test_the_key_is_derived_with_argon2id_not_another_argon2_type():
    from argon2.low_level import Type, hash_secret_raw

    salt = b"\x01" * 16
    expected = hash_secret_raw(
        secret=b"a.b.c.d.e.f", salt=salt, time_cost=1, memory_cost=8, parallelism=1,
        hash_len=32, type=Type.ID,
    )
    assert key_backup._derive("A B c.d e f", salt, FAST) == expected
