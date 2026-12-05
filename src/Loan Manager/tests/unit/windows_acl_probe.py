"""Read a Windows access list for the tests (#105, Q18). Windows only at run time; the parser is
plain text handling, so its own tests run everywhere.

`icacls <path>` prints the path and the first entry on one line, then one entry per line, then a
blank line and a summary:

    C:\\Users\\me\\data\\master_key.key HOST\\me:(F)

    Successfully processed 1 files; Failed processing 0 files
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def parse_icacls(output: str, path: str) -> list[str]:
    """The access-list entries of `icacls <path>` output, one string each, path stripped."""
    entries: list[str] = []
    for number, line in enumerate(output.splitlines()):
        if not line.strip():
            break
        entries.append((line[len(path) :] if number == 0 else line).strip())
    return entries


def access_list(path: Path) -> list[str]:
    command = ["icacls", str(path)]  # noqa: S607 - a test, a fixed system tool
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    return parse_icacls(done.stdout, str(path))


def current_user() -> str:
    command = ["whoami"]  # noqa: S607 - a test, a fixed system tool
    done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
    return done.stdout.strip()


def assert_current_user_only(path: Path, *, directory: bool) -> None:
    """The access list holds ONE entry: this user, full control, set on the object itself
    (not inherited), and a folder's entry passes on to what is made in it."""
    entries = access_list(path)
    assert len(entries) == 1, f"{path.name}: expected one access entry, got {entries}"
    expected = f"{current_user()}:" + ("(OI)(CI)(F)" if directory else "(F)")
    assert entries[0].lower() == expected.lower(), f"{path.name}: {entries[0]} != {expected}"
