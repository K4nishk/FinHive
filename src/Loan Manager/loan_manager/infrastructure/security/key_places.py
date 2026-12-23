"""The drives this PC has, as places the key could live (lane KEY item 7).

A browser cannot pick a folder on the server, so the service lists what it can see: removable
and other drives (each with a `FinHive key` folder) and one folder in the person's own profile.
The list is a convenience; a typed folder path is checked by the same rules.

`platform`, `kernel32`, `env`, `home` and `mount_roots` are for tests (rule 19).
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from loan_manager.infrastructure.security import key_location, windows_acl

KEY_FOLDER = "FinHive key"
PC_FOLDER = "FinHive vault"

_REMOVABLE, _FIXED, _REMOTE = 2, 3, 4  # GetDriveTypeW
_NAME_CHARS = 261
_FILE_PERSISTENT_ACLS = 0x00000008


@dataclass(frozen=True)
class Place:
    folder: str
    label: str
    kind: str  # removable | drive | network | pc
    keeps_access_rules: bool


def _windows_drives(kernel32: object, system: str) -> list[Place]:
    import ctypes

    found = []
    bits = kernel32.GetLogicalDrives()
    for index in range(26):
        if not bits & (1 << index):
            continue
        letter = chr(ord("A") + index) + ":"
        if letter.upper() == system.upper():
            continue  # the PC's own disk is offered as the profile folder instead
        root = letter + "\\"
        kind = {_REMOVABLE: "removable", _FIXED: "drive", _REMOTE: "network"}.get(
            kernel32.GetDriveTypeW(root)
        )
        if kind is None:  # a CD, a RAM disk, or nothing
            continue
        name = ctypes.create_unicode_buffer(_NAME_CHARS)
        flags = ctypes.c_uint32(0)
        if not kernel32.GetVolumeInformationW(
            root, name, _NAME_CHARS, None, None, ctypes.byref(flags), None, 0
        ):
            continue  # an empty card reader
        found.append(
            Place(
                root + KEY_FOLDER,
                f"{letter} {name.value}".strip(),
                kind,
                bool(flags.value & _FILE_PERSISTENT_ACLS),
            )
        )
    return found


def _mounted(roots: Sequence[Path]) -> list[Place]:
    found = []
    for root in roots:
        with contextlib.suppress(OSError):
            for entry in sorted(root.iterdir()):
                with contextlib.suppress(OSError):
                    if not entry.is_dir() or os.path.samefile(entry, "/"):
                        continue  # macOS lists the boot disk under /Volumes too
                    found.append(Place(str(entry / KEY_FOLDER), entry.name, "removable", True))
    return found


def _mount_roots(platform: str, env: Mapping[str, str]) -> list[Path]:
    if platform == "darwin":
        return [Path("/Volumes")]
    user = env.get("USER", "")
    return [Path("/media") / user, Path("/run/media") / user, Path("/mnt")]


def list_places(
    *,
    platform: str | None = None,
    kernel32: object = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    mount_roots: Sequence[Path] | None = None,
) -> list[Place]:
    platform = platform or sys.platform
    env = os.environ if env is None else env
    found: list[Place] = []
    try:
        if platform == "win32":
            if kernel32 is None:  # pragma: no cover - the real Windows object
                import ctypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            found = _windows_drives(kernel32, env.get("SystemDrive", "C:"))
        else:
            roots = _mount_roots(platform, env) if mount_roots is None else mount_roots
            found = _mounted(roots)
    except Exception:  # noqa: BLE001 - no list: the typed path still works
        found = []
    profile = str((Path.home() if home is None else home) / PC_FOLDER)
    found.append(
        Place(
            profile,
            "A folder on this PC",
            "pc",
            windows_acl.volume_keeps_access_rules(profile, platform=platform, kernel32=kernel32),
        )
    )
    return [place for place in found if _allowed(place.folder)]


def same_folder_elsewhere(
    saved: str, places: Sequence[Place], *, pathmod: ModuleType = os.path
) -> list[str]:
    """`saved` as it would read on each other listed drive: Windows can give a drive another
    letter, and macOS or Linux can mount it under another name."""
    roots = [pathmod.dirname(p.folder) for p in places if p.kind != "pc"]
    drive, tail = pathmod.splitdrive(saved)
    if drive:
        letters = [pathmod.splitdrive(root)[0] for root in roots]
        return [letter + tail for letter in letters if letter.upper() != drive.upper()]
    found = []
    for root in roots:
        mounts = pathmod.dirname(root) + pathmod.sep
        if saved.startswith(mounts):
            _, separator, rest = saved[len(mounts) :].partition(pathmod.sep)
            candidate = root + pathmod.sep + rest
            if separator and candidate != saved:
                found.append(candidate)
    return found


def _allowed(folder: str) -> bool:
    try:
        key_location.check_new_place(folder)
    except key_location.PlaceRefused:
        return False
    return True
