"""Restrict a key file and its folder to the current Windows user (#105, decision Q18).

On POSIX the master key and the sign-in signing key are created `0o600` in a `0o700` folder.
Windows ignores those modes, so a key file takes the access rules of its folder: inside the
user profile that is the user, administrators and SYSTEM; under a folder such as `C:\\FinHive`
it is every local user, read access included.

`restrict_to_current_user` replaces the whole access list of a file or folder with ONE entry,
full control for the user running the process, and stops it inheriting from the parent. A
folder's entry is inherited by what is created in it, so a key written afterwards is never
readable by anyone else, not even for an instant.

It calls the Win32 security API through `ctypes` (advapi32, which every Windows has): no new
dependency, and no child process, so there is no PATH or console to trust. Elsewhere it does
nothing and says so by returning False.

A failure raises `KeyAccessError` and the callers stop: a key nobody could restrict is never
left on disk, and never used. The message names the file, never its path, and holds no
exception text (rule 9).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol


class KeyAccessError(OSError):
    """The access list of a key file or its folder could not be restricted to the user."""


class AclBackend(Protocol):
    def restrict(self, path: Path, directory: bool) -> None: ...


def restrict_to_current_user(
    path: Path | str, *, directory: bool, backend: AclBackend | None = None
) -> bool:
    """Make `path` (a folder when `directory`) accessible to the current user only. Returns
    True when it did, False where there is nothing to do (not Windows). Raises
    `KeyAccessError` on any failure. `backend` is for tests; by default the Win32 one."""
    path = Path(path)
    if backend is None:
        if sys.platform != "win32":
            return False
        backend = Win32AclBackend()
    try:
        backend.restrict(path, directory)
    except KeyAccessError:
        raise
    except Exception as exc:  # noqa: BLE001 - re-raised as ours, type name only
        raise KeyAccessError(
            f"could not restrict access to {path.name} ({type(exc).__name__})"
        ) from None
    return True


# An access list with one entry: full control for one SID, and the list is protected, so it
# does not inherit from the parent. A folder's entry passes on to files and folders made in it.
_FILE_SDDL = "D:PAI(A;;FA;;;{sid})"
_FOLDER_SDDL = "D:PAI(A;OICI;FA;;;{sid})"

_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SDDL_REVISION_1 = 1
_ERROR_INSUFFICIENT_BUFFER = 122


class Win32AclBackend:
    """The real thing. Only ever built on Windows; tests pass their own backend."""

    def restrict(self, path: Path, directory: bool) -> None:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        void_p = ctypes.c_void_p

        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [void_p]
        kernel32.LocalFree.restype = void_p
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [void_p, ctypes.POINTER(void_p)]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(void_p),
            ctypes.POINTER(wintypes.ULONG),
        ]
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        advapi32.GetSecurityDescriptorDacl.argtypes = [
            void_p,
            ctypes.POINTER(wintypes.BOOL),
            ctypes.POINTER(void_p),
            ctypes.POINTER(wintypes.BOOL),
        ]
        advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
        advapi32.SetNamedSecurityInfoW.argtypes = [
            wintypes.LPWSTR,
            ctypes.c_int,
            wintypes.DWORD,
            void_p,
            void_p,
            void_p,
            void_p,
        ]
        advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD

        def fail(step: str, code: int) -> KeyAccessError:
            return KeyAccessError(f"could not restrict access to {path.name} ({step}: {code})")

        # 1. the SID of the user running this process
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
        ):
            raise fail("token", ctypes.get_last_error())
        try:
            needed = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(needed))
            if ctypes.get_last_error() != _ERROR_INSUFFICIENT_BUFFER or needed.value == 0:
                raise fail("user size", ctypes.get_last_error())
            buffer = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(
                token, _TOKEN_USER, buffer, needed.value, ctypes.byref(needed)
            ):
                raise fail("user", ctypes.get_last_error())
        finally:
            kernel32.CloseHandle(token)
        sid_pointer = void_p.from_buffer(buffer).value  # TOKEN_USER starts with the SID pointer
        text = void_p()
        if not advapi32.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
            raise fail("sid text", ctypes.get_last_error())
        try:
            sid = ctypes.wstring_at(text.value)
        finally:
            kernel32.LocalFree(text)

        # 2. an access list with that one entry, then put it on the file or folder
        sddl = (_FOLDER_SDDL if directory else _FILE_SDDL).format(sid=sid)
        descriptor = void_p()
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
        ):
            raise fail("descriptor", ctypes.get_last_error())
        try:
            present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), void_p()
            if not advapi32.GetSecurityDescriptorDacl(
                descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
            ):
                raise fail("dacl", ctypes.get_last_error())
            if not present.value or not dacl.value:
                raise fail("dacl missing", 0)
            code = advapi32.SetNamedSecurityInfoW(
                str(path),
                _SE_FILE_OBJECT,
                _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
                None,
                None,
                dacl,
                None,
            )
            if code != 0:
                raise fail("set", code)
        finally:
            kernel32.LocalFree(descriptor)


_FILE_PERSISTENT_ACLS = 0x00000008  # GetVolumeInformationW: the file system keeps access lists
_MAX_PATH_CHARS = 1024


def volume_keeps_access_rules(
    path: Path | str, *, platform: str | None = None, kernel32: object = None
) -> bool:
    """False when the drive under `path` cannot keep a Windows access list (FAT, exFAT: most
    pendrives). Elsewhere, and when Windows does not answer, True: the restriction is then tried,
    and its failure is what stops. `platform` and `kernel32` are for tests."""
    if (platform or sys.platform) != "win32":
        return True
    try:
        import ctypes

        if kernel32 is None:  # pragma: no cover - the real Windows object
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        root = ctypes.create_unicode_buffer(_MAX_PATH_CHARS)
        if not kernel32.GetVolumePathNameW(str(path), root, _MAX_PATH_CHARS):
            return True
        flags = ctypes.c_uint32(0)
        if not kernel32.GetVolumeInformationW(
            root.value, None, 0, None, None, ctypes.byref(flags), None, 0
        ):
            return True
    except Exception:  # noqa: BLE001 - no answer: try the restriction, which fails loudly
        return True
    return bool(flags.value & _FILE_PERSISTENT_ACLS)


__all__ = [
    "KeyAccessError",
    "Win32AclBackend",
    "restrict_to_current_user",
    "volume_keeps_access_rules",
]
