"""Windows key access (#105, decision Q18): the master key and the signing key, and the folders
they live in, are restricted to the current user.

The Windows tests read the real access list with `icacls` and run in the Windows CI job; they
skip elsewhere ("Windows access list"). Everything else here runs on every platform: it puts a
recording stand-in where the Win32 call goes and proves WHEN the call is made (folder before
key, file after) and that a failure stops key creation and leaves no key behind.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from loan_manager.infrastructure.security import windows_acl
from loan_manager.infrastructure.security.key_provider import (
    KeyConfigurationError,
    load_or_create_keys,
)

from tests.unit import windows_acl_probe as probe

ON_WINDOWS = sys.platform == "win32"
WINDOWS_ONLY = pytest.mark.skipif(not ON_WINDOWS, reason="Windows access list")
NOT_WINDOWS = pytest.mark.skipif(ON_WINDOWS, reason="off-Windows behaviour")


class Recorder:
    """Stands in for `windows_acl.restrict_to_current_user`. Notes what it was asked to
    restrict and, at that moment, what the folder holds (for a file: the folder it sits in),
    and can be told to fail on a chosen call, after running `before_fail` (another launch
    doing something at that moment)."""

    def __init__(self, fail_on: str | None = None, before_fail=None) -> None:
        self.calls: list[tuple[str, bool, object]] = []  # (name, directory, folder contents)
        self.fail_on = fail_on  # "folder" or "file"
        self.before_fail = before_fail

    def __call__(self, path, *, directory, backend=None):
        path = Path(path)
        holder = path if directory else path.parent
        state = sorted(p.name for p in holder.iterdir())
        self.calls.append((path.name, directory, state))
        if self.fail_on == ("folder" if directory else "file"):
            if self.before_fail is not None:
                self.before_fail()
            raise windows_acl.KeyAccessError(f"could not restrict access to {path.name} (test)")
        return True


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", rec)
    return rec


# --- restrict_to_current_user itself ---------------------------------------------------


@NOT_WINDOWS
def test_off_windows_it_does_nothing_and_says_so(tmp_path):
    assert windows_acl.restrict_to_current_user(tmp_path, directory=True) is False


def test_it_hands_the_path_and_the_kind_to_the_backend(tmp_path):
    seen = []

    class Backend:
        def restrict(self, path, directory):
            seen.append((path, directory))

    assert windows_acl.restrict_to_current_user(tmp_path / "k", directory=False, backend=Backend())
    assert seen == [(tmp_path / "k", False)]


def test_a_backend_failure_is_a_key_access_error_with_no_exception_text(tmp_path):
    class Backend:
        def restrict(self, path, directory):
            raise RuntimeError(r"secret detail C:\Users\someone\master_key.key")

    with pytest.raises(windows_acl.KeyAccessError) as caught:
        windows_acl.restrict_to_current_user(
            tmp_path / "master_key.key", directory=False, backend=Backend()
        )
    text = str(caught.value)
    assert "RuntimeError" in text and "master_key.key" in text
    assert "secret detail" not in text and "someone" not in text


def test_a_key_access_error_from_the_backend_passes_through(tmp_path):
    class Backend:
        def restrict(self, path, directory):
            raise windows_acl.KeyAccessError("could not restrict access to k (set: 5)")

    with pytest.raises(windows_acl.KeyAccessError, match="set: 5"):
        windows_acl.restrict_to_current_user(tmp_path, directory=True, backend=Backend())


# --- the master key --------------------------------------------------------------------


def test_the_master_key_folder_then_the_temporary_file_are_restricted_before_the_key_is_published(
    tmp_path, recorder
):
    """S6: the access list belongs to the file, so it is restricted BEFORE `os.link` gives
    the file its final name. Nothing is restricted or removed after the key is published."""
    key_file = tmp_path / "encryption" / "master_key.key"
    load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    names = [(name, directory) for name, directory, _ in recorder.calls]
    assert [d for _, d in names] == [True, False]
    assert names[0][0] == "encryption" and names[1][0].startswith(".master_key.")
    folder_call, file_call = recorder.calls
    assert folder_call[2] == []  # the folder holds nothing yet
    assert "master_key.key" not in file_call[2]  # the key is not yet published
    assert not [p for p in key_file.parent.iterdir() if p.name != "master_key.key"]


def test_a_key_another_launch_published_is_never_removed_by_a_failed_restriction(
    tmp_path, monkeypatch
):
    """S6: launch A fails to restrict while launch B has already adopted a key at the final
    name. A must remove only its own temporary file."""
    key_file = tmp_path / "encryption" / "master_key.key"

    def other_launch_publishes():
        if not key_file.exists():
            key_file.write_bytes(b"FINHIVE_KEY_VERSION=1\n")

    monkeypatch.setattr(
        windows_acl,
        "restrict_to_current_user",
        Recorder(fail_on="file", before_fail=other_launch_publishes),
    )
    with pytest.raises(KeyConfigurationError):
        load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert key_file.read_bytes() == b"FINHIVE_KEY_VERSION=1\n"
    assert [p.name for p in key_file.parent.iterdir()] == ["master_key.key"]


def test_a_folder_that_cannot_be_restricted_stops_key_creation_before_any_key_byte(
    tmp_path, monkeypatch
):
    rec = Recorder(fail_on="folder")
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", rec)
    key_file = tmp_path / "encryption" / "master_key.key"
    with pytest.raises(KeyConfigurationError) as caught:
        load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert "no key was created" in str(caught.value)
    assert not key_file.exists()
    assert list(key_file.parent.iterdir()) == []  # no temporary key file either


def test_a_new_key_that_cannot_be_restricted_is_never_published_and_stops_the_app(
    tmp_path, monkeypatch
):
    rec = Recorder(fail_on="file")
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", rec)
    key_file = tmp_path / "encryption" / "master_key.key"
    with pytest.raises(KeyConfigurationError):
        load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert not key_file.exists()
    assert list(key_file.parent.iterdir()) == []


def test_the_failure_message_holds_no_path_and_no_key_material(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on="file"))
    key_file = tmp_path / "encryption" / "master_key.key"
    with pytest.raises(KeyConfigurationError) as caught:
        load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert str(tmp_path) not in str(caught.value)


def test_an_existing_key_file_and_its_folder_are_restricted_on_every_launch(tmp_path, recorder):
    """S5 (Q92): a key made by an older version, on an older Python, or copied in has the
    access list of its folder. Each launch fixes that, folder first, then file."""
    key_file = tmp_path / "encryption" / "master_key.key"
    load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    recorder.calls.clear()
    load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert [(name, directory) for name, directory, _ in recorder.calls] == [
        ("encryption", True),
        ("master_key.key", False),
    ]


@pytest.mark.parametrize("fail_on", ["folder", "file"])
def test_an_existing_key_that_cannot_be_restricted_is_refused_and_never_deleted(
    tmp_path, monkeypatch, fail_on
):
    """S5 (Q92): refuse to use the key, say what to do, and leave the key byte for byte."""
    key_file = tmp_path / "encryption" / "master_key.key"
    first = load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    before = key_file.read_bytes()
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on=fail_on))
    with pytest.raises(KeyConfigurationError) as caught:
        load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert key_file.read_bytes() == before
    assert "Nothing was deleted" in str(caught.value)
    assert str(tmp_path) not in str(caught.value) and first.key_data().hex() not in str(
        caught.value
    )


def test_the_refusal_names_the_two_ways_out(tmp_path, monkeypatch):
    """N6: a drive that cannot hold access rules (FAT, exFAT) lands here too."""
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on="folder"))
    with pytest.raises(KeyConfigurationError) as caught:
        load_or_create_keys(env={}, key_file=tmp_path / "e" / "k.key", db_paths=[])
    assert "NTFS" in str(caught.value) and "user profile" in str(caught.value)


# --- the icacls output parser ----------------------------------------------------------


def test_the_icacls_parser_reads_one_entry_and_many():
    one = "C:\\d\\k.key HOST\\me:(F)\n\nSuccessfully processed 1 files; Failed processing 0 files\n"
    assert probe.parse_icacls(one, "C:\\d\\k.key") == ["HOST\\me:(F)"]
    many = (
        "C:\\d HOST\\me:(OI)(CI)(F)\n"
        "         NT AUTHORITY\\SYSTEM:(I)(OI)(CI)(F)\n"
        "         BUILTIN\\Administrators:(I)(OI)(CI)(F)\n\n"
        "Successfully processed 1 files; Failed processing 0 files\n"
    )
    assert probe.parse_icacls(many, "C:\\d") == [
        "HOST\\me:(OI)(CI)(F)",
        "NT AUTHORITY\\SYSTEM:(I)(OI)(CI)(F)",
        "BUILTIN\\Administrators:(I)(OI)(CI)(F)",
    ]


# --- Windows: the real access lists (the Windows CI job; not run elsewhere) -------------


@WINDOWS_ONLY
def test_windows_master_key_file_and_folder_are_for_the_current_user_only(tmp_path):
    key_file = tmp_path / "encryption" / "master_key.key"
    load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    probe.assert_current_user_only(key_file, directory=False)
    probe.assert_current_user_only(key_file.parent, directory=True)


@WINDOWS_ONLY
def test_windows_a_second_restriction_changes_nothing(tmp_path):
    folder = tmp_path / "keys"
    folder.mkdir()
    windows_acl.restrict_to_current_user(folder, directory=True)
    first = probe.access_list(folder)
    windows_acl.restrict_to_current_user(folder, directory=True)
    assert probe.access_list(folder) == first


@WINDOWS_ONLY
def test_windows_an_existing_broad_key_file_is_restricted_on_load(tmp_path):
    """S5 (Q92): give Everyone read access to the key and its folder, as an install under
    C:\\FinHive would have, then start again."""
    key_file = tmp_path / "encryption" / "master_key.key"
    ring = load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    for target, grant in ((key_file.parent, "*S-1-1-0:(OI)(CI)R"), (key_file, "*S-1-1-0:R")):
        command = ["icacls", str(target), "/grant", grant]  # noqa: S607
        subprocess.run(command, check=True, capture_output=True)  # noqa: S603
    assert len(probe.access_list(key_file)) > 1  # the loosening took
    again = load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert again.key_data() == ring.key_data()  # the same key, not a new one
    probe.assert_current_user_only(key_file, directory=False)
    probe.assert_current_user_only(key_file.parent, directory=True)
