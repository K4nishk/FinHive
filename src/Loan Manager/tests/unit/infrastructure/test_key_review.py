"""The findings of the security review of lane KEY (2026-12-23), each held by a test.

Keys are made up; folders are under `tmp_path`.
"""

from __future__ import annotations

import os

import pytest
from loan_manager.infrastructure.security import key_custody, key_location, key_move
from loan_manager.infrastructure.security.key_store import FolderKeyStore, KeyNotSavedError

from tests.unit.infrastructure.test_key_move import World, _no_key_in_the_environment  # noqa: F401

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
