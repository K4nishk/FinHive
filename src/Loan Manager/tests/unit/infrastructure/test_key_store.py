"""The `KeyStore` port and its adapters, and the saved location (lane KEY item 1, Q212).

Every key here is made up, every folder is under `tmp_path`.
"""

from __future__ import annotations

import base64
import json
import ntpath
import os

import pytest
from loan_manager.infrastructure.security import key_location, key_store, windows_acl
from loan_manager.infrastructure.security.key_store import (
    END_MARK,
    KEY_FILE_NAME,
    NEXT_NAME,
    FolderKeyStore,
    KeyDamagedError,
    KeyNotSavedError,
    KeyNotThereError,
    KeyPlace,
    LocalKeyFile,
)


def _master(n: int) -> str:
    return base64.b64encode(bytes([n]) * 32).decode("ascii")


ONE = {"FINHIVE_MASTER_KEY_V1": _master(1), "FINHIVE_KEY_VERSION": "1"}
TWO = {
    "FINHIVE_MASTER_KEY_V1": _master(1),
    "FINHIVE_MASTER_KEY_V2": _master(2),
    "FINHIVE_KEY_VERSION": "2",
}


class MemoryKeyStore:
    """A second adapter, to hold the port to its contract: what a password manager would be."""

    def __init__(self) -> None:
        self._values: dict[str, str] | None = None

    def exists(self):
        return self._values is not None

    def read(self):
        if self._values is None:
            raise KeyNotThereError
        return dict(self._values)

    def write(self, values):
        self._values = dict(values)

    def delete(self):
        self._values = None

    def describe(self):
        return KeyPlace("memory", "in memory", True)


@pytest.fixture(params=["folder", "local_file", "fake"])
def store(request, tmp_path):
    if request.param == "folder":
        return FolderKeyStore(tmp_path / "drive" / "FinHive key")
    if request.param == "local_file":
        return LocalKeyFile(tmp_path / "data" / "encryption" / KEY_FILE_NAME)
    return MemoryKeyStore()


# ---- the contract: the same for every adapter ------------------------------------------------


def test_an_empty_store_has_no_key(store):
    assert store.exists() is False
    with pytest.raises(KeyNotThereError):
        store.read()


def test_what_is_written_is_what_is_read(store):
    store.write(ONE)

    assert store.exists() is True
    assert store.read() == ONE


def test_a_second_write_replaces_the_first(store):
    store.write(ONE)
    store.write(TWO)

    assert store.read() == TWO


def test_delete_removes_the_key_and_is_safe_twice(store):
    store.write(ONE)

    store.delete()
    store.delete()

    assert store.exists() is False


def test_describe_names_the_place_and_never_the_key(store):
    store.write(ONE)

    place = store.describe()

    assert place.kind and place.place
    assert _master(1) not in repr(place)


# ---- the folder on a drive --------------------------------------------------------------------


def _drive(tmp_path, **kwargs) -> FolderKeyStore:
    return FolderKeyStore(tmp_path / "drive" / "FinHive key", **kwargs)


def test_a_damaged_key_file_is_damaged_not_missing(tmp_path):
    store = _drive(tmp_path)
    store.write(ONE)
    store.path.write_text("FINHIVE_MASTER_KEY_V1=abc\n", encoding="utf-8")

    assert store.exists() is True
    with pytest.raises(KeyDamagedError) as caught:
        store.read()
    assert str(store.folder) not in str(caught.value)


def test_a_rename_that_never_happens_leaves_the_old_key(tmp_path, monkeypatch):
    store = _drive(tmp_path)
    store.write(ONE)

    def pulled_out(src, dst):
        raise OSError(5, "the drive went")

    monkeypatch.setattr(key_store.os, "replace", pulled_out)
    with pytest.raises(KeyNotSavedError):
        store.write(TWO)

    assert store.read() == ONE


def test_a_rename_that_stops_half_way_leaves_the_new_copy_readable(tmp_path, monkeypatch):
    # FAT and exFAT: the old name can be gone and the new one not yet given.
    store = _drive(tmp_path)
    store.write(ONE)

    def half_way(src, dst):
        os.unlink(dst)
        raise OSError(5, "the drive went")

    monkeypatch.setattr(key_store.os, "replace", half_way)
    with pytest.raises(KeyNotSavedError):
        store.write(TWO)

    assert store.read() == TWO


def test_the_only_good_copy_is_never_truncated_by_the_next_write(tmp_path, monkeypatch):
    store = _drive(tmp_path)
    store.folder.mkdir(parents=True)
    body = "".join(f"{k}={v}\n" for k, v in TWO.items()) + END_MARK + "\n"
    (store.folder / NEXT_NAME).write_text(body, encoding="utf-8")

    def full_disk(fd, data):
        raise OSError(28, "no space")

    monkeypatch.setattr(key_store.os, "write", full_disk)
    with pytest.raises(KeyNotSavedError):
        store.write(TWO)

    assert store.read() == TWO


def test_a_half_written_next_copy_is_never_taken_for_the_key(tmp_path):
    store = _drive(tmp_path)
    store.folder.mkdir(parents=True)
    # complete lines, but no end mark: the write stopped
    (store.folder / NEXT_NAME).write_text(
        "".join(f"{k}={v}\n" for k, v in ONE.items()), encoding="utf-8"
    )

    with pytest.raises(KeyDamagedError):
        store.read()


def test_a_write_that_reads_back_wrong_is_not_taken(tmp_path, monkeypatch):
    store = _drive(tmp_path)
    store.write(ONE)
    real_write = os.write

    def flaky(fd, data):
        return real_write(fd, data.replace(_master(2).encode(), _master(9).encode()))

    monkeypatch.setattr(key_store.os, "write", flaky)
    with pytest.raises(KeyNotSavedError):
        store.write(TWO)

    assert store.read() == ONE


def test_a_drive_without_access_rules_is_allowed_and_said(tmp_path):
    calls = []
    store = _drive(
        tmp_path,
        keeps_rules=lambda path: False,
        restrict=lambda target, *, directory: calls.append(target),
    )

    store.write(ONE)

    assert store.read() == ONE
    assert calls == []
    assert store.describe().keeps_access_rules is False


def test_a_new_folder_and_file_get_the_access_rules(tmp_path):
    calls = []
    store = _drive(
        tmp_path,
        keeps_rules=lambda path: True,
        restrict=lambda target, *, directory: calls.append((target.name, directory)),
    )

    store.write(ONE)

    assert calls == [("FinHive key", True), (NEXT_NAME, False)]


def test_a_folder_that_holds_other_files_keeps_its_own_rules(tmp_path):
    calls = []
    folder = tmp_path / "Documents"
    folder.mkdir()
    (folder / "letter.txt").write_text("x", encoding="utf-8")
    store = FolderKeyStore(
        folder,
        keeps_rules=lambda path: True,
        restrict=lambda target, *, directory: calls.append((target.name, directory)),
    )

    store.write(ONE)

    assert calls == [(NEXT_NAME, False)]


def test_a_drive_that_should_restrict_and_cannot_is_refused(tmp_path):
    def refuse(target, *, directory):
        raise windows_acl.KeyAccessError("no")

    store = _drive(tmp_path, keeps_rules=lambda path: True, restrict=refuse)

    with pytest.raises(KeyNotSavedError):
        store.write(ONE)
    assert store.exists() is False


class _Kernel32:
    def __init__(self, flags: int, ok: bool = True) -> None:
        self.flags, self.ok = flags, ok

    def GetVolumePathNameW(self, path, buffer, size):  # noqa: N802 - the Windows name
        buffer.value = "E:\\"
        return 1

    def GetVolumeInformationW(self, root, name, n, serial, length, flags, fs, fs_len):  # noqa: N802
        flags._obj.value = self.flags
        return int(self.ok)


@pytest.mark.parametrize(
    ("flags", "ok", "expected"),
    [(0x00000008, True, True), (0x00000000, True, False), (0x00000000, False, True)],
    ids=["ntfs", "exfat", "no-answer"],
)
def test_windows_says_whether_the_drive_keeps_access_rules(tmp_path, flags, ok, expected):
    kept = windows_acl.volume_keeps_access_rules(
        tmp_path, platform="win32", kernel32=_Kernel32(flags, ok)
    )

    assert kept is expected


# ---- the saved location -----------------------------------------------------------------------


def test_the_location_file_holds_the_kind_and_the_path_never_the_key(tmp_path):
    file = tmp_path / "data" / "key_location.json"
    drive = str(tmp_path / "drive")
    FolderKeyStore(drive).write(ONE)

    key_location.save(file, key_location.KeyLocation("folder", drive))

    assert json.loads(file.read_text()) == {"version": 1, "store": "folder", "path": drive}
    assert key_location.load(file) == key_location.KeyLocation("folder", drive)
    assert key_location.open_store(key_location.load(file)).read() == ONE


def test_no_location_file_means_none_was_saved(tmp_path):
    assert key_location.load(tmp_path / "key_location.json") is None
    assert key_location.is_saved(tmp_path / "key_location.json") is False


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        '{"version": 1, "store": "folder"}',
        '{"version": 2, "store": "folder", "path": "/x"}',
        '{"version": 1, "store": "password_manager", "path": "x"}',
        '{"version": 1, "store": "folder", "path": ""}',
        "[]",
    ],
)
def test_a_location_file_that_cannot_be_used_is_still_a_saved_location(tmp_path, text):
    file = tmp_path / "key_location.json"
    file.write_text(text, encoding="utf-8")

    assert key_location.is_saved(file) is True
    with pytest.raises(key_location.LocationUnreadableError):
        key_location.load(file)


def test_a_location_the_os_will_not_show_counts_as_saved(tmp_path, monkeypatch):
    def denied(path, *args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(key_location.os, "lstat", denied)

    assert key_location.is_saved(tmp_path / "key_location.json") is True


# ---- places that may not hold the key ---------------------------------------------------------


def _refused(text, forbidden, **kwargs) -> str:
    with pytest.raises(key_location.PlaceRefused) as caught:
        key_location.check_place(text, forbidden, **kwargs)
    assert text.strip() == "" or text.strip() not in str(caught.value)
    return caught.value.code


@pytest.fixture
def finhive(tmp_path):
    root = tmp_path / "FinHive"
    (root / "data").mkdir(parents=True)
    return root


@pytest.mark.parametrize("sub", ["", "data", "data/encryption", "new folder", "data/../x"])
def test_a_folder_inside_finhive_is_refused(finhive, sub):
    assert _refused(str(finhive / sub), [finhive]) == "inside_finhive"


def test_a_dot_dot_path_back_into_finhive_is_refused(finhive, tmp_path):
    assert _refused(f"{tmp_path}/usb/../FinHive/data", [finhive]) == "inside_finhive"


def test_a_symlink_into_finhive_is_refused(finhive, tmp_path):
    # faked for the platforms that cannot make one (rule 19)
    link = str(tmp_path / "shortcut")

    code = _refused(
        link, [finhive], realpath=lambda p: str(finhive / "data") if p == link else p
    )

    assert code == "inside_finhive"


def test_another_case_of_the_same_folder_is_refused(finhive):
    # macOS and Windows: one folder under either spelling. The text alone must say so, for a
    # disk that does not answer `samefile`.
    code = _refused(
        str(finhive).upper() + "/KEYS", [finhive], samefile=lambda a, b: False
    )

    assert code == "inside_finhive"


def test_another_name_of_the_same_folder_is_refused(finhive, tmp_path):
    # a UNC name, a mapped drive, `subst`: only the file system knows they are one folder
    share = str(tmp_path / "share")

    code = _refused(
        share + "/keys",
        [finhive],
        samefile=lambda a, b: a == share and b == os.path.realpath(str(finhive)),
    )

    assert code == "inside_finhive"


@pytest.mark.parametrize(
    "text",
    [
        "C:\\FinHive\\data",
        "c:\\finhive\\DATA\\",
        "C:\\FinHive\\sub\\..\\data",
        "\\\\?\\C:\\FinHive\\data",
        "C:/FinHive/keys",
    ],
)
def test_windows_spellings_of_the_finhive_folder_are_refused(text):
    code = _refused(
        text,
        ["C:\\FinHive"],
        pathmod=ntpath,
        realpath=ntpath.normpath,
        samefile=lambda a, b: False,
    )

    assert code == "inside_finhive"


def test_a_windows_junction_into_finhive_is_refused():
    code = _refused(
        "D:\\link",
        ["C:\\FinHive"],
        pathmod=ntpath,
        realpath=lambda p: "C:\\FinHive\\data" if p == "D:\\link" else p,
        samefile=lambda a, b: False,
    )

    assert code == "inside_finhive"


def test_a_folder_beside_finhive_with_a_longer_name_is_allowed(finhive, tmp_path):
    chosen = str(tmp_path / "FinHive vault")

    assert key_location.check_place(chosen, [finhive]) == os.path.realpath(chosen)


@pytest.mark.parametrize("text", ["", "   ", "keys", "./keys", "a\x00b", "x" * 1001])
def test_a_text_that_is_not_a_full_folder_path_is_refused(finhive, text):
    assert _refused(text, [finhive]) == "not_a_folder_path"


def test_a_file_is_not_a_folder(finhive, tmp_path):
    file = tmp_path / "note.txt"
    file.write_text("x", encoding="utf-8")

    assert _refused(str(file), [finhive]) == "not_a_folder"


# ---- the app's own forbidden folders -----------------------------------------------------------


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """An installed FinHive under `tmp_path`: the release folder, its data folder elsewhere (as
    `FINHIVE_DATA_DIR` allows) and a ledger elsewhere again (`FINHIVE_DB_PATH`)."""
    from loan_manager import config

    release = tmp_path / "release"
    (release / "src" / "Loan Manager").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "ledgers").mkdir()
    monkeypatch.setattr(config, "BASE_DIR", release / "src" / "Loan Manager")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "elsewhere" / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "ledgers" / "loans.db")
    return tmp_path


@pytest.mark.parametrize(
    "inside",
    ["release", "release/web/dist", "release/keys", "elsewhere/data/keys", "ledgers/keys"],
)
def test_the_release_the_data_folder_and_the_ledgers_folder_are_refused(installed, inside):
    with pytest.raises(key_location.PlaceRefused):
        key_location.check_new_place(str(installed / inside))


@pytest.mark.parametrize("outside", ["elsewhere/keys", "usb/FinHive key"])
def test_a_folder_outside_all_three_is_allowed(installed, outside):
    chosen = str(installed / outside)

    assert key_location.check_new_place(chosen) == os.path.realpath(chosen)


def test_an_app_folder_that_is_not_under_src_is_its_own_boundary(tmp_path, monkeypatch):
    from loan_manager import config

    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "app")

    assert config.finhive_folder() == tmp_path / "app"


def test_a_real_symlink_into_finhive_is_refused_where_the_system_makes_one(installed):
    link = installed / "shortcut"
    try:
        link.symlink_to(installed / "release", target_is_directory=True)
    except OSError:  # Windows without the right: the faked test above covers the branch
        return

    with pytest.raises(key_location.PlaceRefused):
        key_location.check_new_place(str(link / "keys"))
