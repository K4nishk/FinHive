"""The findings of the security review of lane KEY (2026-12-23), each held by a test.

Keys are made up; folders are under `tmp_path`.
"""

from __future__ import annotations

import base64
import json
import ntpath
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from finhive_app.infrastructure.security import (
    key_backup,
    key_custody,
    key_location,
    key_log,
    key_move,
    key_places,
    key_rotation,
)
from finhive_app.infrastructure.security.key_provider import (
    KeyConfigurationError,
    load_or_create_keys,
)
from finhive_app.infrastructure.security.key_store import (
    FolderKeyStore,
    KeyNotSavedError,
    KeyStoreError,
)

from tests.sqlite_support import committed_connection
from tests.unit.infrastructure.test_key_move import (  # noqa: F401
    CHEAP,
    WORDS,
    World,
    _no_key_in_the_environment,
)

# ---- M1: one folder under two names -----------------------------------------------------------


def _two_names_two_identities(monkeypatch):
    """The OS gives two identities for one folder (a share that points back at this PC)."""
    monkeypatch.setattr(os.path, "samefile", lambda a, b: str(a) == str(b))


def _move_to_an_alias(w, tmp_path, monkeypatch):
    alias = tmp_path / "mapped"
    alias.symlink_to(tmp_path / "driveA")
    _two_names_two_identities(monkeypatch)
    return lambda: key_move.move(
        source=w.source,
        folder=str(alias / "FinHive key"),
        ring=w.ledger.ring,
        location_file=w.location,
        dbs=[w.ledger.db],
    )


def test_a_move_to_another_name_of_the_same_folder_keeps_the_key(tmp_path, monkeypatch):
    w = World(tmp_path, start="drive")
    held = w.source.read()
    move = _move_to_an_alias(w, tmp_path, monkeypatch)

    outcome = move()

    assert not outcome.old_copy_left
    assert w.source.read() == held
    assert w.next_start().masters == w.ledger.ring.masters


def _fail_writes(monkeypatch, *, after: int, only: str | None = None):
    """Folder writes past the first `after` fail (for the folder name `only`, when given)."""
    real = FolderKeyStore.write
    calls: list[int] = []

    def write(self, values):
        if only is None or only in str(self.folder):
            calls.append(1)
            if len(calls) > after:
                raise KeyNotSavedError
        real(self, values)

    monkeypatch.setattr(FolderKeyStore, "write", write)


def test_a_new_place_that_cannot_take_the_key_back_leaves_it_at_the_old_one(
    tmp_path, monkeypatch
):
    w = World(tmp_path, start="drive")
    held = w.source.read()
    move = _move_to_an_alias(w, tmp_path, monkeypatch)
    _fail_writes(monkeypatch, after=1, only="mapped")

    with pytest.raises(key_move.MoveRefused) as refused:
        move()

    assert refused.value.code == "not_saved"
    assert w.source.read() == held
    assert w.location.read_bytes() == w.old_location


def test_a_key_that_cannot_be_written_back_anywhere_is_said(tmp_path, monkeypatch):
    w = World(tmp_path, start="drive")
    move = _move_to_an_alias(w, tmp_path, monkeypatch)
    _fail_writes(monkeypatch, after=1)

    with pytest.raises(key_move.MoveRefused) as refused:
        move()

    assert refused.value.code == "new_copy_lost"


def _saved_place_is_the_data_folder_by_another_name(w, tmp_path, monkeypatch):
    alias = tmp_path / "mapped"
    alias.symlink_to(w.ledger.key_file.parent)
    key_location.save(w.location, key_location.KeyLocation("folder", str(alias)))
    _two_names_two_identities(monkeypatch)
    return FolderKeyStore(alias)


def test_removing_a_leftover_never_removes_the_saved_places_only_key(tmp_path, monkeypatch):
    w = World(tmp_path, start="data folder")
    store = _saved_place_is_the_data_folder_by_another_name(w, tmp_path, monkeypatch)

    ring = w.next_start()

    assert ring.masters == w.ledger.ring.masters
    assert key_custody.ring_of(store.read()).masters == ring.masters


def test_a_leftover_removal_that_cannot_write_back_keeps_the_key_in_the_data_folder(
    tmp_path, monkeypatch, caplog
):
    w = World(tmp_path, start="data folder")
    _saved_place_is_the_data_folder_by_another_name(w, tmp_path, monkeypatch)
    _fail_writes(monkeypatch, after=0)

    with caplog.at_level("ERROR"):
        ring = w.next_start()

    assert w.ledger.key_file.exists() and not w.location.exists()
    assert w.next_start().masters == ring.masters
    assert "written back" in caplog.text and str(tmp_path) not in caplog.text


# ---- S3: undo only when the old place is really saved again -----------------------------------


def _saved_but_not_readable_back(monkeypatch):
    def load(_file):
        raise key_location.LocationUnreadableError

    monkeypatch.setattr(key_location, "load", load)


def test_the_new_key_stays_when_the_old_location_cannot_be_put_back(tmp_path, monkeypatch):
    w = World(tmp_path, start="data folder")
    _saved_but_not_readable_back(monkeypatch)
    real = type(w.location).unlink

    def unlink(self, *args, **kwargs):
        if self == w.location:
            raise PermissionError
        real(self, *args, **kwargs)

    monkeypatch.setattr(type(w.location), "unlink", unlink)

    with pytest.raises(key_move.MoveRefused) as refused:
        w.move()

    assert refused.value.code == "location_not_saved"
    assert w.location.exists()
    assert FolderKeyStore(w.new).read()  # the saved place has its key
    assert w.old_file.read_bytes() == w.old_key


def test_putting_the_old_location_back_never_leaves_half_a_file(tmp_path, monkeypatch):
    w = World(tmp_path, start="drive")
    _saved_but_not_readable_back(monkeypatch)

    def half(self, data):
        with open(self, "wb") as handle:
            handle.write(data[: len(data) // 2])
        raise OSError

    monkeypatch.setattr(type(w.location), "write_bytes", half)

    with pytest.raises(key_move.MoveRefused):
        w.move()

    assert w.location.read_bytes() == w.old_location


def test_a_location_that_cannot_be_read_first_is_left_alone(tmp_path, monkeypatch):
    w = World(tmp_path, start="drive")
    real = type(w.location).read_bytes

    def read_bytes(self):
        if self == w.location:
            raise PermissionError
        return real(self)

    monkeypatch.setattr(type(w.location), "read_bytes", read_bytes)

    with pytest.raises(key_move.MoveRefused) as refused:
        w.move()
    monkeypatch.undo()

    assert refused.value.code == "location_not_saved"
    assert w.location.read_bytes() == w.old_location
    assert not (w.new / "master_key.key").exists()


# ---- S1: the saved place takes only the owner's key ------------------------------------------


def vals(byte: int, version: int = 1) -> dict[str, str]:
    """A made-up key."""
    return {
        "FINHIVE_KEY_VERSION": str(version),
        f"FINHIVE_MASTER_KEY_V{version}": base64.b64encode(bytes([byte]) * 32).decode(),
    }


def _recorded(w) -> set[str]:
    return set(json.loads(w.location.read_text()).get("check", {}))


def test_a_move_records_a_check_value_and_never_the_key(tmp_path):
    w = World(tmp_path, start="data folder")
    master = w.source.read()["FINHIVE_MASTER_KEY_V1"]

    w.move()

    assert _recorded(w) == {"1"}
    assert master not in w.location.read_text()
    assert base64.b64decode(master).hex() not in w.location.read_text()


def test_a_restore_refuses_another_key_even_when_the_ledger_cannot_tell(tmp_path):
    w = World(tmp_path, start="data folder")
    w.move()
    saved = w.location.read_bytes()

    with pytest.raises(key_move.MoveRefused) as refused:
        key_move.restore(
            backup_text=key_backup.export_backup(vals(9), WORDS, CHEAP),
            words=WORDS,
            folder=str(tmp_path / "evil"),
            location_file=w.location,
            dbs=[],
        )

    assert refused.value.code == "other_key"
    assert w.location.read_bytes() == saved
    assert not (tmp_path / "evil").exists()


def _load(w):
    return load_or_create_keys(
        env={}, key_file=w.ledger.key_file, db_paths=[], location_file=w.location
    )


def test_a_load_refuses_another_key_at_the_saved_place(tmp_path):
    w = World(tmp_path, start="data folder")
    w.move()
    FolderKeyStore(w.new).write(vals(9))

    with pytest.raises(KeyStoreError):
        _load(w)


def test_a_location_without_a_check_value_opens_and_gains_it(tmp_path):
    w = World(tmp_path, start="drive")
    assert _recorded(w) == set()

    assert w.next_start().masters == w.ledger.ring.masters

    assert _recorded(w) == {"1"}


def test_a_rotation_adds_its_check_value_only_once_it_has_finished(tmp_path, monkeypatch):
    w = World(tmp_path, start="data folder")
    old = w.source.read()
    w.move()
    store = FolderKeyStore(w.new)
    real = key_rotation.reencrypt

    def cut(*_args):
        raise RuntimeError

    monkeypatch.setattr(key_rotation, "reencrypt", cut)
    with pytest.raises(key_rotation.RotationRefused):
        w.ledger.rotate(store=store)
    ring = w.next_start()  # pending: the new key opens, and is not yet required

    assert set(ring.masters) == {1, 2} and _recorded(w) == {"1"}
    saved = json.loads(w.location.read_text())["check"]
    assert key_location.matches(saved, old) and key_location.matches(saved, store.read())

    monkeypatch.setattr(key_rotation, "reencrypt", real)
    assert w.ledger.start_up(ring, store=store) == "finished"
    w.next_start()

    assert _recorded(w) == {"1", "2"}
    assert not key_location.matches(json.loads(w.location.read_text())["check"], old)


def test_the_restore_command_refuses_another_key_while_a_place_is_saved(
    tmp_path, monkeypatch, capsys
):
    w = World(tmp_path, start="data folder")
    w.move()
    w.new.rename(tmp_path / "in-a-drawer")
    backup = tmp_path / "theirs.json"
    backup.write_text(key_backup.export_backup(vals(9), WORDS, CHEAP))
    monkeypatch.setattr(key_backup, "_ask_passphrase", lambda: WORDS)

    code = key_backup.main(
        ["restore", str(backup)],
        data_dir=tmp_path / "data",
        key_file=w.ledger.key_file,
        db_paths=[],
        location_file=w.location,
    )

    assert code == 1 and "another key" in capsys.readouterr().err
    assert w.location.exists() and not w.ledger.key_file.exists()


# ---- S4: a file ledger can need a newer key than the one offered -----------------------------


def _stamp_one_row_with_version_2(db) -> None:
    """What a rotation that was cut off leaves: rows added under the new key."""
    with committed_connection(db) as conn:
        changed = conn.execute(
            "UPDATE securities SET key_version = 2 WHERE rowid = (SELECT min(rowid) FROM securities)"
        ).rowcount
    assert changed == 1


def test_an_old_backup_is_refused_on_a_ledger_that_also_needs_a_newer_key(tmp_path):
    w = World(tmp_path, start="drive")
    backup = key_backup.export_backup(w.source.read(), WORDS, CHEAP)
    _stamp_one_row_with_version_2(w.ledger.db)

    with pytest.raises(key_move.MoveRefused) as refused:
        key_move.restore(
            backup_text=backup,
            words=WORDS,
            folder=str(w.new),
            location_file=w.location,
            dbs=[w.ledger.db],
        )

    assert refused.value.code == "does_not_open_ledger"
    assert w.location.read_bytes() == w.old_location


def test_an_old_key_at_the_saved_place_is_refused_the_same_way(tmp_path):
    w = World(tmp_path, start="drive")
    _stamp_one_row_with_version_2(w.ledger.db)

    with pytest.raises(KeyConfigurationError):
        w.next_start()


# ---- S7: a drive that comes back under another name ------------------------------------------


def _listed(monkeypatch, *drives):
    places = [
        key_places.Place(str(d / "FinHive key"), d.name, "removable", True) for d in drives
    ]
    monkeypatch.setattr(key_places, "list_places", lambda **_: places)


def _came_back_as(w, tmp_path, monkeypatch, name="driveC"):
    (tmp_path / "driveB").rename(tmp_path / name)
    _listed(monkeypatch, tmp_path / name)
    now = tmp_path / name / "FinHive key"
    if sys.platform == "win32":  # both folders are on C:, so no letter changes here
        # `test_a_new_drive_letter_is_tried_on_windows` tests how the letters are tried.
        monkeypatch.setattr(key_places, "same_folder_elsewhere", lambda *_: [str(now)])
    return now


def _saved_path(w) -> str:
    return json.loads(w.location.read_text())["path"]


def test_the_key_drive_is_found_under_its_new_name(tmp_path, monkeypatch):
    w = World(tmp_path, start="data folder")
    w.move()
    now = _came_back_as(w, tmp_path, monkeypatch)

    assert w.next_start().masters == w.ledger.ring.masters

    assert _saved_path(w) == str(now) and _recorded(w) == {"1"}
    moves = key_log.read(w.ledger.key_file.parent)
    assert [(m.action, m.user_number) for m in moves] == [("moved", None)]


def test_another_key_in_that_folder_on_another_drive_is_not_taken(tmp_path, monkeypatch):
    w = World(tmp_path, start="data folder")
    w.move()
    saved = w.location.read_bytes()
    FolderKeyStore(_came_back_as(w, tmp_path, monkeypatch)).write(vals(9))

    with pytest.raises(KeyStoreError):
        _load(w)

    assert w.location.read_bytes() == saved


def test_without_a_check_value_no_other_drive_is_searched(tmp_path, monkeypatch):
    w = World(tmp_path, start="drive")  # a location file from before the check value
    (tmp_path / "driveA").rename(tmp_path / "driveC")
    _listed(monkeypatch, tmp_path / "driveC")

    with pytest.raises(KeyStoreError):
        w.next_start()


def test_a_new_drive_letter_is_tried_on_windows():
    places = [
        key_places.Place("E:\\FinHive key", "E:", "removable", False),
        key_places.Place("F:\\FinHive key", "F:", "removable", False),
        key_places.Place("C:\\Users\\a\\FinHive vault", "A folder on this PC", "pc", True),
    ]

    found = key_places.same_folder_elsewhere("E:\\keys\\mine", places, pathmod=ntpath)

    assert found == ["F:\\keys\\mine"]


# ---- N1 to N3 --------------------------------------------------------------------------------


def test_a_link_waiting_at_the_half_written_name_is_not_written_through(tmp_path):
    drive = tmp_path / "usb"
    drive.mkdir()
    target = tmp_path / "elsewhere"
    (drive / "master_key.next").symlink_to(target)
    store = FolderKeyStore(drive)

    store.write(vals(5))

    assert not target.exists()
    assert not (drive / "master_key.key").is_symlink() and store.read() == vals(5)


def test_a_folder_swapped_for_one_inside_finhive_after_the_check_gets_no_key(tmp_path):
    w = World(tmp_path, start="data folder")
    inside = tmp_path / "data" / "swapped-in"
    inside.mkdir()
    (tmp_path / "driveB").mkdir()
    w.new.symlink_to(inside)

    with pytest.raises(key_move.MoveRefused) as refused:
        w.move()

    assert refused.value.code == "not_saved"
    assert list(inside.iterdir()) == [] and w.old_file.exists() and not w.location.exists()


def _backup_asking(**kdf) -> str:
    doc = json.loads(key_backup.export_backup(vals(1), WORDS, CHEAP))
    doc["kdf"].update(kdf)
    return json.dumps(doc)


@pytest.mark.parametrize(
    "text",
    [
        "[" * 100_000,
        _backup_asking(time_cost=float("inf")),
        _backup_asking(memory_kib=256 * 1024),
    ],
    ids=["nested too deep", "infinity", "too much memory"],
)
def test_a_backup_that_would_break_or_starve_the_service_is_not_opened(monkeypatch, text):
    def derived(*_args):
        raise AssertionError("argon2 ran")

    monkeypatch.setattr(key_backup, "_derive", derived)

    with pytest.raises(key_backup.NotAKeyBackupError):
        key_backup.open_backup(text, WORDS)


def test_finhives_own_backups_still_open():
    assert key_backup.open_backup(key_backup.export_backup(vals(1), WORDS), WORDS) == vals(1)


# ---- an older backup of the same key is called that, not "another key" ------------------------


def _moved_and_rotated(tmp_path):
    w = World(tmp_path, start="data folder")
    old = w.source.read()
    w.move()
    store = FolderKeyStore(w.new)
    w.ledger.rotate(store=store)
    w.next_start()  # records the new master's check value
    return w, key_backup.export_backup(old, WORDS, CHEAP)


def test_a_backup_from_before_a_rotation_is_refused_as_not_opening_the_ledger(tmp_path):
    w, backup = _moved_and_rotated(tmp_path)

    with pytest.raises(key_move.MoveRefused) as refused:
        key_move.restore(
            backup_text=backup,
            words=WORDS,
            folder=str(tmp_path / "new"),
            location_file=w.location,
            dbs=[],
        )

    assert refused.value.code == "does_not_open_ledger"
    assert not (tmp_path / "new").exists()


def test_the_restore_command_still_names_the_backup_from_before_the_rotation(
    tmp_path, monkeypatch, capsys
):
    w, backup = _moved_and_rotated(tmp_path)
    w.new.rename(tmp_path / "in-a-drawer")
    (tmp_path / "backup.json").write_text(backup)
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "before-key-rotation-20261223_120000.db").write_bytes(b"")
    monkeypatch.setattr(key_backup, "_ask_passphrase", lambda: WORDS)

    code = key_backup.main(
        ["restore", str(tmp_path / "backup.json")],
        data_dir=tmp_path / "data",
        key_file=w.ledger.key_file,
        db_paths=[],
        backup_dir=backups,
        location_file=w.location,
    )

    said = capsys.readouterr().err
    assert code == 1 and "does not read this ledger" in said
    assert "before-key-rotation-20261223_120000.db" in said
    assert not w.ledger.key_file.exists()


# ---- the second check: the rescue after a rotation, and a drive pulled at the start ------------


def _rotate(w) -> None:
    key_rotation.rotate(
        engine=w.ledger.engine,
        key_file=w.ledger.key_file,
        backup=lambda: None,
        env={},
        today=date(2026, 12, 23),
        others_alive=lambda: False,
        adopt_ring=lambda ring: None,
        after=lambda: None,
        store=w.source,
        in_use=w.ledger.ring,
    )


def _older_ledger_put_back(tmp_path):
    """The rescue: rotated, no new key backup, the drive lost, the older ledger put back."""
    w = World(tmp_path, start="drive")
    w.next_start()
    old_key = w.source.read()
    backup = key_backup.export_backup(old_key, WORDS, CHEAP)
    w.ledger.engine.dispose()
    before = tmp_path / "before.db"
    with closing(sqlite3.connect(w.ledger.db)) as here, closing(sqlite3.connect(before)) as copy:
        here.backup(copy)
    _rotate(w)
    key_custody.record_check(w.location, w.ledger.key_file, w.source.read())
    assert set(key_location.load(w.location).check) == {"1", "2"}
    w.source.delete()
    w.ledger.engine.dispose()
    for tail in ("-wal", "-shm"):
        Path(f"{w.ledger.db}{tail}").unlink(missing_ok=True)
    shutil.copy(before, w.ledger.db)
    return w, old_key, backup


def test_the_older_ledger_and_its_key_backup_open_after_a_rotation(tmp_path):
    w, old_key, backup = _older_ledger_put_back(tmp_path)

    key_move.restore(
        backup_text=backup,
        words=WORDS,
        folder=str(w.new),
        location_file=w.location,
        dbs=[w.ledger.db],
        key_file=w.ledger.key_file,
    )

    assert FolderKeyStore(w.new).read() == old_key
    assert set(key_location.load(w.location).check) == {"1"}  # that key alone, or no start
    assert set(w.next_start().masters) == {1}


def test_the_restore_command_opens_the_older_ledger_too(tmp_path, monkeypatch):
    w, _old_key, backup = _older_ledger_put_back(tmp_path)
    (tmp_path / "backup.json").write_text(backup)
    monkeypatch.setattr(key_backup, "_ask_passphrase", lambda: WORDS)

    code = key_backup.main(
        ["restore", str(tmp_path / "backup.json")],
        data_dir=tmp_path / "slot",
        key_file=w.ledger.key_file,
        db_paths=[w.ledger.db],
        backup_dir=tmp_path,
        location_file=w.location,
    )

    assert code == 0 and w.ledger.key_file.exists() and not w.location.exists()


def test_a_drive_pulled_at_the_start_puts_no_key_beside_the_ledger(tmp_path, monkeypatch):
    w = World(tmp_path, start="drive")
    w.next_start()
    record = key_custody.record_check

    def pulled(*args):
        record(*args)
        shutil.move(w.source.folder, tmp_path / "gone")
        Path(w.source.folder).write_text("not a folder")

    monkeypatch.setattr(key_custody, "record_check", pulled)
    w.next_start()

    assert not w.ledger.key_file.exists()
    assert w.location.exists()
