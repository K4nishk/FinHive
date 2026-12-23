"""Loading, rotating and backing up a key kept outside FinHive (lane KEY item 2, Q212, Q213).

The rule that matters most: once a place is saved, a missing key NEVER makes a new one. Every
key is made up and every folder is under `tmp_path`.
"""

from __future__ import annotations

import base64
import os
import shutil

import pytest
from loan_manager import config
from loan_manager.infrastructure.security import (
    key_backup,
    key_custody,
    key_location,
    key_provider,
    key_rotation,
    key_store,
)
from loan_manager.infrastructure.security.key_provider import (
    KeyConfigurationError,
    load_or_create_keys,
)
from loan_manager.infrastructure.security.key_store import (
    FolderKeyStore,
    KeyNotThereError,
    KeyStoreError,
    LocalKeyFile,
)

from tests.unit.infrastructure.test_key_rotation import TODAY, _Ledger

_KEY_VARS = ("FINHIVE_KEY_VERSION", "FINHIVE_MASTER_KEY_V1", "FINHIVE_DATABASE_URL")


@pytest.fixture(autouse=True)
def _no_key_in_the_environment(monkeypatch):
    for name in _KEY_VARS:
        monkeypatch.delenv(name, raising=False)


def _master(n: int) -> str:
    return base64.b64encode(bytes([n]) * 32).decode("ascii")


class Moved:
    """A ledger whose key has been moved to a pretend drive, with the place saved."""

    def __init__(self, tmp_path) -> None:
        self.ledger = _Ledger(tmp_path)
        self.drive = tmp_path / "drive" / "FinHive key"
        self.store = FolderKeyStore(self.drive)
        self.store.write(LocalKeyFile(self.ledger.key_file).read())
        self.location = tmp_path / "data" / "key_location.json"
        key_location.save(self.location, key_location.KeyLocation("folder", str(self.drive)))
        self.ledger.key_file.unlink()

    def load(self):
        return load_or_create_keys(
            env={},
            key_file=self.ledger.key_file,
            db_paths=[self.ledger.db],
            location_file=self.location,
        )

    def unplug(self):
        self.drive.parent.rename(self.drive.parent.with_name("unplugged"))


@pytest.fixture
def moved(tmp_path):
    made = Moved(tmp_path)
    yield made
    made.ledger.close()


def _key_files(root) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("master_key*"))


def test_the_key_is_read_from_the_saved_place(moved, tmp_path):
    ring = moved.load()

    assert ring.key_data() == moved.ledger.ring.key_data()
    assert not moved.ledger.key_file.exists()


def _unplug(moved):
    moved.unplug()


def _empty_the_drive(moved):
    moved.store.path.unlink()


def _damage_the_key(moved):
    moved.store.path.write_text("not a key\n", encoding="utf-8")


def _damage_the_location(moved):
    moved.location.write_text("{", encoding="utf-8")


def _unknown_store(moved):
    moved.location.write_text(
        '{"version": 1, "store": "password_manager", "path": "x"}', encoding="utf-8"
    )


@pytest.mark.parametrize(
    "break_it",
    [_unplug, _empty_the_drive, _damage_the_key, _damage_the_location, _unknown_store],
)
@pytest.mark.parametrize("ledger_is_empty", [False, True], ids=["with-loans", "empty-ledger"])
def test_a_saved_place_without_the_key_never_makes_a_new_one(
    moved, tmp_path, break_it, ledger_is_empty
):
    # An empty ledger is where a first start WOULD make a key: the saved place alone stops it.
    if ledger_is_empty:
        moved.ledger.close()
        moved.ledger.db.unlink()
        for side in ("-wal", "-shm"):
            moved.ledger.db.with_name(moved.ledger.db.name + side).unlink(missing_ok=True)
    break_it(moved)
    before = _key_files(tmp_path)

    with pytest.raises(KeyStoreError) as caught:
        moved.load()

    assert _key_files(tmp_path) == before
    assert str(tmp_path) not in str(caught.value)


def test_the_default_load_reads_the_data_folders_location(moved, monkeypatch):
    # The app, its tools and the seeder name no key file: they must all find the saved place.
    monkeypatch.setattr(config, "KEY_FILE", moved.ledger.key_file)
    monkeypatch.setattr(config, "DB_PATH", moved.ledger.db)
    monkeypatch.setattr(config, "DATA_DIR", moved.location.parent)

    ring = load_or_create_keys(env={})

    assert ring.key_data() == moved.ledger.ring.key_data()
    assert not moved.ledger.key_file.exists()


def test_a_key_that_does_not_read_the_ledger_is_refused_not_replaced(moved, tmp_path):
    moved.store.write({"FINHIVE_MASTER_KEY_V1": _master(9), "FINHIVE_KEY_VERSION": "1"})

    with pytest.raises(KeyConfigurationError, match="cannot read"):
        moved.load()

    assert not moved.ledger.key_file.exists()


def test_a_key_from_the_environment_works_as_before(moved):
    moved.unplug()
    env = {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": _master(0x42)}

    ring = load_or_create_keys(
        env=env,
        key_file=moved.ledger.key_file,
        db_paths=[],
        location_file=moved.location,
    )

    assert ring.masters == {1: b"\x42" * 32}


def test_a_leftover_copy_is_removed_once_the_saved_place_is_proven(moved):
    moved.ledger.key_file.write_text(moved.store.path.read_text(), encoding="utf-8")
    stray = moved.ledger.key_file.with_name(".master_key.abc.tmp")
    stray.write_text(moved.store.path.read_text(), encoding="utf-8")

    moved.load()

    assert not moved.ledger.key_file.exists() and not stray.exists()


def test_a_leftover_copy_with_another_key_is_kept(moved):
    other = f"FINHIVE_KEY_VERSION=1\nFINHIVE_MASTER_KEY_V1={_master(7)}\n"
    moved.ledger.key_file.write_text(other, encoding="utf-8")

    moved.load()

    assert moved.ledger.key_file.read_text(encoding="utf-8") == other


def test_a_leftover_copy_stays_when_the_drive_is_missing(moved):
    moved.ledger.key_file.write_text(moved.store.path.read_text(), encoding="utf-8")
    moved.unplug()

    with pytest.raises(KeyNotThereError):
        moved.load()

    assert moved.ledger.key_file.exists()


@pytest.mark.parametrize(
    ("break_it", "word"),
    [
        (_unplug, "missing"),
        (_damage_the_key, "damaged"),
        (_damage_the_location, "location_unreadable"),
    ],
)
def test_the_reason_is_a_fixed_word(moved, monkeypatch, break_it, word):
    monkeypatch.setattr(config, "KEY_FILE", moved.ledger.key_file)
    monkeypatch.setattr(config, "DB_PATH", moved.ledger.db)
    monkeypatch.setattr(config, "DATA_DIR", moved.location.parent)
    break_it(moved)

    assert key_custody.saved_key_problem({}) == word


def test_a_wrong_key_at_the_saved_place_says_so(moved, monkeypatch):
    monkeypatch.setattr(config, "KEY_FILE", moved.ledger.key_file)
    monkeypatch.setattr(config, "DB_PATH", moved.ledger.db)
    monkeypatch.setattr(config, "DATA_DIR", moved.location.parent)
    moved.store.write({"FINHIVE_MASTER_KEY_V1": _master(9), "FINHIVE_KEY_VERSION": "1"})

    assert key_custody.saved_key_problem({}) == "wrong_key"


def test_hosted_mode_does_not_look_at_a_saved_place(moved):
    moved.unplug()

    with pytest.raises(KeyConfigurationError, match="environment"):
        load_or_create_keys(
            env={"FINHIVE_HOSTED": "1"},
            key_file=moved.ledger.key_file,
            db_paths=[],
            location_file=moved.location,
        )


def test_a_new_key_is_announced_without_its_path_in_the_log(tmp_path, caplog):
    load_or_create_keys(env={}, key_file=tmp_path / "enc" / "master_key.key", db_paths=[])

    assert "Created a new master" in caplog.text
    assert str(tmp_path) not in caplog.text


# ---- rotation ---------------------------------------------------------------------------------


def _rotate(moved, **more):
    kwargs = dict(store=moved.store, in_use=moved.ledger.ring)
    kwargs.update(more)
    return moved.ledger.rotate(**kwargs)


def test_rotation_writes_the_new_key_to_the_drive_and_nowhere_else(moved):
    version = _rotate(moved)

    assert version == 2
    assert moved.store.read()["FINHIVE_KEY_VERSION"] == "2"
    assert not moved.ledger.key_file.exists()
    assert moved.load().current_version == 2  # and it reads the re-encrypted ledger


def test_the_rotation_record_stays_in_the_data_folder(moved):
    _rotate(moved)

    assert (moved.ledger.key_file.parent / "rotation.json").is_file()
    assert not (moved.drive / "rotation.json").exists()


@pytest.mark.parametrize("where", ["write", "rename-before", "rename-half", "read-back"])
def test_a_rotation_stopped_at_the_drive_leaves_one_good_key(moved, monkeypatch, where):
    real_replace, real_write = os.replace, os.write

    def replace(src, dst):
        if str(dst).endswith(key_store.KEY_FILE_NAME) and str(moved.drive) in str(dst):
            if where == "rename-half":
                os.unlink(dst)
            raise OSError(5, "the drive went")
        return real_replace(src, dst)

    def write(fd, data):
        if key_store.END_MARK.encode() in data:
            if where == "write":
                real_write(fd, data[:30])
                raise OSError(28, "full")
            return real_write(fd, data[:-40])  # a flaky stick: less arrives than was sent
        return real_write(fd, data)

    if where.startswith("rename"):
        monkeypatch.setattr(key_store.os, "replace", replace)
    else:
        monkeypatch.setattr(key_store.os, "write", write)

    with pytest.raises(key_rotation.RotationRefused) as caught:
        _rotate(moved)
    monkeypatch.undo()

    assert caught.value.code == "key_not_saved"
    assert moved.ledger.adopted == []  # no row moved to a key that only memory holds
    ring = moved.load()  # verifies that the ledger is read
    assert ring.key_data(1) == moved.ledger.ring.key_data(1)


def test_a_rotation_stopped_after_the_drive_is_finished_by_the_next_start(moved, monkeypatch):
    def broken(engine, ring):
        raise RuntimeError("stopped")

    monkeypatch.setattr(key_rotation, "reencrypt", broken)
    with pytest.raises(key_rotation.RotationRefused, match="reencrypt_pending"):
        _rotate(moved)
    monkeypatch.undo()

    outcome = moved.ledger.start_up(moved.load(), store=moved.store)

    assert outcome == "finished"
    assert moved.load().current_version == 2


@pytest.mark.parametrize("drive", ["unplugged", "another FinHive's"])
def test_rotation_refuses_a_drive_that_does_not_hold_this_key(moved, drive):
    if drive == "unplugged":
        moved.unplug()
    else:
        moved.store.write({"FINHIVE_MASTER_KEY_V1": _master(9), "FINHIVE_KEY_VERSION": "1"})
    there = moved.store.path.read_text() if moved.store.path.exists() else None

    with pytest.raises(key_rotation.RotationRefused, match="key_not_there"):
        _rotate(moved)

    assert moved.ledger.calls == []  # no backup, no new key, nothing adopted
    assert (moved.store.path.read_text() if moved.store.path.exists() else None) == there
    assert not moved.ledger.key_file.exists()


def test_a_start_up_rotation_goes_to_the_drive(moved):
    from datetime import timedelta

    moved.ledger.start_up(moved.load(), store=moved.store)  # counts from today

    outcome = moved.ledger.start_up(
        moved.load(), today=TODAY + timedelta(days=91), store=moved.store
    )

    assert outcome == "rotated"
    assert moved.store.read()["FINHIVE_KEY_VERSION"] == "2"
    assert not moved.ledger.key_file.exists()


# ---- the Container: rotation and backup go through the store ------------------------------


@pytest.fixture
def app_on_a_drive(moved, monkeypatch):
    from loan_manager.container import Container
    from loan_manager.infrastructure.database.session import DatabaseSession

    monkeypatch.setattr(config, "KEY_FILE", moved.ledger.key_file)
    monkeypatch.setattr(config, "DB_PATH", moved.ledger.db)
    monkeypatch.setattr(config, "DATA_DIR", moved.location.parent)
    DatabaseSession.initialize(moved.ledger.db)
    container = Container()
    yield container, moved
    container.shutdown()


def test_the_key_backup_is_of_the_key_on_the_drive(app_on_a_drive):
    container, moved = app_on_a_drive

    _name, words, text = container.export_key_backup()

    assert key_backup.open_backup(text, words) == moved.store.read()


def test_the_key_backup_is_refused_when_the_drive_is_out(app_on_a_drive):
    container, moved = app_on_a_drive
    container.get_key_ring()
    moved.unplug()

    with pytest.raises(key_rotation.RotationRefused, match="key_not_there"):
        container.export_key_backup()


def test_the_container_rotates_through_the_saved_place(app_on_a_drive, monkeypatch):
    container, moved = app_on_a_drive
    seen = {}

    def rotate(**kwargs):
        seen.update(kwargs)
        return 2

    monkeypatch.setattr(key_rotation, "rotate", rotate)
    container.rotate_key()

    assert seen["store"].describe().place == str(moved.drive)
    assert seen["in_use"].key_data() == moved.ledger.ring.key_data()


# ---- the restore command ----------------------------------------------------------------------


def _backup_of(store, tmp_path) -> str:
    cheap = {"time_cost": 1, "memory_kib": 64, "parallelism": 1}
    file = tmp_path / "backup.json"
    file.write_text(key_backup.export_backup(store.read(), "a.b.c.d.e.f", cheap), "utf-8")
    return str(file)


def _restore_command(moved, tmp_path, backup, monkeypatch) -> int:
    monkeypatch.setattr(key_backup, "_ask_passphrase", lambda: "a b c d e f")
    return key_backup.main(
        ["restore", backup],
        data_dir=tmp_path / "data",
        key_file=moved.ledger.key_file,
        db_paths=[moved.ledger.db],
        backup_dir=tmp_path / "data" / "backups",
        location_file=moved.location,
    )


def test_the_restore_command_leaves_a_working_saved_place_alone(moved, tmp_path, monkeypatch):
    backup = _backup_of(moved.store, tmp_path)

    assert _restore_command(moved, tmp_path, backup, monkeypatch) == 1

    assert not moved.ledger.key_file.exists()
    assert moved.location.exists()


def test_the_restore_command_takes_the_place_of_a_lost_drive(moved, tmp_path, monkeypatch):
    backup = _backup_of(moved.store, tmp_path)
    shutil.rmtree(moved.drive.parent)

    assert _restore_command(moved, tmp_path, backup, monkeypatch) == 0

    assert not moved.location.exists()  # FinHive asks for a new place at the next start
    assert moved.load().key_data() == moved.ledger.ring.key_data()


@pytest.mark.parametrize(
    "kdf",
    [
        {"time_cost": 3, "memory_kib": 64 * 1024 * 1024, "parallelism": 4},
        {"time_cost": 100000, "memory_kib": 64, "parallelism": 1},
    ],
)
def test_a_backup_file_cannot_ask_for_unbounded_work(monkeypatch, kdf):
    import json

    doc = json.loads(
        key_backup.export_backup(
            {"FINHIVE_KEY_VERSION": "1"},
            "a.b",
            {"time_cost": 1, "memory_kib": 64, "parallelism": 1},
        )
    )
    doc["kdf"].update(kdf)
    asked = []
    monkeypatch.setattr(key_backup, "_derive", lambda *a: asked.append(a) or b"\0" * 32)

    with pytest.raises(key_backup.NotAKeyBackupError):
        key_backup.open_backup(json.dumps(doc), "a b")

    assert asked == []
