"""The drives offered as places for the key (lane KEY item 7). Windows is a faked `kernel32`,
macOS and Linux are folders under `tmp_path` (rule 19: no platform skip)."""

from __future__ import annotations

import os

import pytest
from loan_manager.infrastructure.security import key_places

_DRIVES = {  # letter: (GetDriveTypeW, volume name or None for no media, flags)
    "C": (3, "OS", 0x8),
    "E": (2, "KINGSTON", 0x0),
    "F": (3, "SEAGATE", 0x8),
    "G": (5, "A CD", 0x8),
    "H": (2, None, 0x0),
    "Z": (4, "share", 0x8),
}


class _Kernel32:
    def GetLogicalDrives(self):  # noqa: N802 - the Windows name
        return sum(1 << (ord(letter) - ord("A")) for letter in _DRIVES)

    def GetDriveTypeW(self, root):  # noqa: N802
        return _DRIVES[root[0]][0]

    def GetVolumeInformationW(self, root, name, n, serial, length, flags, fs, fs_len):  # noqa: N802
        label = _DRIVES.get(root[0], (0, "OS", 0x8))[1]
        if label is None:
            return 0
        if name is not None:
            name.value = label
        flags._obj.value = _DRIVES.get(root[0], (0, "", 0x8))[2]
        return 1

    def GetVolumePathNameW(self, path, buffer, size):  # noqa: N802
        buffer.value = "C:\\"
        return 1


@pytest.fixture(autouse=True)
def _nothing_is_forbidden(monkeypatch):
    # The Windows paths here are not real on this machine; the rules have their own tests.
    monkeypatch.setattr(key_places.key_location, "check_new_place", lambda folder: folder)


def test_windows_lists_the_other_drives_and_the_profile_folder(tmp_path):
    places = key_places.list_places(
        platform="win32", kernel32=_Kernel32(), env={"SystemDrive": "C:"}, home=tmp_path
    )

    assert [(p.folder, p.label, p.kind, p.keeps_access_rules) for p in places] == [
        ("E:\\FinHive key", "E: KINGSTON", "removable", False),
        ("F:\\FinHive key", "F: SEAGATE", "drive", True),
        ("Z:\\FinHive key", "Z: share", "network", True),
        (str(tmp_path / "FinHive vault"), "A folder on this PC", "pc", True),
    ]


def test_macos_lists_the_volumes_but_not_the_boot_disk(tmp_path):
    volumes = tmp_path / "Volumes"
    (volumes / "STICK").mkdir(parents=True)
    (volumes / "a-file").write_text("", encoding="utf-8")
    os.symlink("/", volumes / "Macintosh HD")

    places = key_places.list_places(platform="darwin", home=tmp_path, mount_roots=[volumes])

    assert [(p.label, p.kind) for p in places] == [
        ("STICK", "removable"),
        ("A folder on this PC", "pc"),
    ]
    assert places[0].folder == str(volumes / "STICK" / "FinHive key")


def test_linux_looks_where_drives_are_mounted():
    roots = key_places._mount_roots("linux", {"USER": "asha"})

    assert [r.as_posix() for r in roots] == ["/media/asha", "/run/media/asha", "/mnt"]


def test_a_list_that_fails_still_offers_the_profile_folder(tmp_path):
    class Broken:
        def GetLogicalDrives(self):  # noqa: N802
            raise OSError("no answer")

        def GetVolumePathNameW(self, *_a):  # noqa: N802
            raise OSError("no answer")

    places = key_places.list_places(platform="win32", kernel32=Broken(), env={}, home=tmp_path)

    assert [p.kind for p in places] == ["pc"]


def test_a_place_the_rules_refuse_is_not_offered(tmp_path, monkeypatch):
    def refuse(folder):
        if "KINGSTON" in folder:
            raise key_places.key_location.PlaceRefused("inside_finhive")
        return folder

    monkeypatch.setattr(key_places.key_location, "check_new_place", refuse)
    volumes = tmp_path / "Volumes"
    (volumes / "KINGSTON").mkdir(parents=True)

    places = key_places.list_places(platform="darwin", home=tmp_path, mount_roots=[volumes])

    assert [p.kind for p in places] == ["pc"]
