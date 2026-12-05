"""Windows key access (#105, decision Q18): the master key and the signing key, and the folders
they live in, are restricted to the current user.

The Windows tests read the real access list with `icacls` and run in the Windows CI job; they
skip elsewhere ("Windows access list"). Everything else here runs on every platform: it puts a
recording stand-in where the Win32 call goes and proves WHEN the call is made (folder before
key, file after) and that a failure stops key creation and leaves no key behind.
"""

from __future__ import annotations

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
    restrict and, at that moment, what a folder holds (a file: whether it exists), and can be
    told to fail on a chosen call."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[tuple[str, bool, object]] = []  # (name, directory, contents or exists)
        self.fail_on = fail_on  # "folder" or "file"

    def __call__(self, path, *, directory, backend=None):
        path = Path(path)
        state = sorted(p.name for p in path.iterdir()) if directory else path.exists()
        self.calls.append((path.name, directory, state))
        if self.fail_on == ("folder" if directory else "file"):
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


def test_the_master_key_folder_is_restricted_before_the_key_exists_and_the_file_after(
    tmp_path, recorder
):
    key_file = tmp_path / "encryption" / "master_key.key"
    load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert recorder.calls == [
        ("encryption", True, []),  # the folder exists and holds no key yet
        ("master_key.key", False, True),  # the key file was written, then restricted
    ]
    assert not [p for p in key_file.parent.iterdir() if p.name != "master_key.key"]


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


def test_a_key_file_that_cannot_be_restricted_is_removed_and_stops_the_app(tmp_path, monkeypatch):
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


def test_an_existing_key_file_is_not_restricted_again_on_a_normal_launch(tmp_path, recorder):
    key_file = tmp_path / "encryption" / "master_key.key"
    load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    recorder.calls.clear()
    load_or_create_keys(env={}, key_file=key_file, db_paths=[])
    assert recorder.calls == []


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
