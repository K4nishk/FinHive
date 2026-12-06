"""The local provider's signing key and its folder are restricted to the current Windows user
(#105, decision Q18). The recording stand-in and the Windows tests are in
tests/unit/infrastructure/test_windows_acl.py; these run on every platform except the last."""

from __future__ import annotations

import subprocess
import sys

import pytest
from loan_manager.application.interfaces.identity import InvalidTokenError
from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider
from loan_manager.infrastructure.security import windows_acl

from tests.unit import windows_acl_probe as probe
from tests.unit.infrastructure.test_windows_acl import Recorder

WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows access list")


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", rec)
    return rec


def test_the_folder_then_the_temporary_key_are_restricted_before_the_key_is_published(
    tmp_path, ledger_sessions, recorder
):
    """S6: the temporary file is restricted BEFORE `os.link` publishes it, and nothing is
    restricted or removed after a link that may have found another launch's key."""
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    provider._signing_key()
    assert [(n.split(".")[0], d) for n, d, _ in recorder.calls] == [
        ("auth", True),
        ("signing", False),
    ]
    folder_call, file_call = recorder.calls
    assert folder_call[2] == []  # no key byte yet
    assert "signing.key" not in file_call[2]  # not yet published
    assert [p.name for p in (tmp_path / "auth").iterdir()] == ["signing.key"]


def test_a_new_signing_key_that_cannot_be_restricted_is_never_published_and_logged_without_a_path(
    tmp_path, ledger_sessions, monkeypatch, caplog
):
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on="file"))
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    with pytest.raises(InvalidTokenError):
        provider._signing_key()
    assert list((tmp_path / "auth").iterdir()) == []  # no key, no temporary file
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "could not be restricted" in logged and str(tmp_path) not in logged


def test_a_key_another_launch_published_is_never_removed_by_a_failed_restriction(
    tmp_path, ledger_sessions, monkeypatch
):
    """S6: a second launch finds the key already there; a failed restriction must not delete
    the file the first launch holds in memory."""
    key = tmp_path / "auth" / "signing.key"

    def other_launch_publishes():
        if not key.exists():
            key.write_text("ab" * 32)

    monkeypatch.setattr(
        windows_acl,
        "restrict_to_current_user",
        Recorder(fail_on="file", before_fail=other_launch_publishes),
    )
    with pytest.raises(InvalidTokenError):
        LocalIdentityProvider(tmp_path / "auth", ledger_sessions)._signing_key()
    assert key.read_text() == "ab" * 32


def test_a_new_signing_key_folder_that_cannot_be_restricted_is_not_left_behind(
    tmp_path, ledger_sessions, monkeypatch
):
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on="folder"))
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    with pytest.raises(InvalidTokenError):
        provider._signing_key()
    assert not (tmp_path / "auth").exists()  # the next call tries again, never trusts it


def test_an_account_file_cannot_be_written_in_a_folder_that_could_not_be_restricted(
    tmp_path, ledger_sessions, monkeypatch
):
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on="folder"))
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    with pytest.raises(windows_acl.KeyAccessError):
        provider.add_account("owner@finhive.local", "a-long-enough-password")
    assert not (tmp_path / "auth").exists()


def test_the_accounts_file_is_restricted_before_it_is_given_its_name(
    tmp_path, ledger_sessions, recorder
):
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    provider.add_account("owner@finhive.local", "a-long-enough-password")
    assert [(n.split(".")[0], d) for n, d, _ in recorder.calls] == [
        ("auth", True),
        ("accounts", False),
    ]
    assert "accounts.json" not in recorder.calls[1][2]


def test_a_failed_restriction_of_the_accounts_file_writes_nothing(
    tmp_path, ledger_sessions, monkeypatch
):
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on="file"))
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    with pytest.raises(windows_acl.KeyAccessError):
        provider.add_account("owner@finhive.local", "a-long-enough-password")
    assert list((tmp_path / "auth").iterdir()) == []


def _existing_install(tmp_path, ledger_sessions):
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    provider.add_account("owner@finhive.local", "a-long-enough-password")
    provider._signing_key()
    return provider


def test_an_existing_folder_key_and_accounts_file_are_restricted_on_every_start(
    tmp_path, ledger_sessions, recorder
):
    """S5 (Q92): an install made by an older version, or copied in, keeps the access list of
    its folder until a start fixes it."""
    _existing_install(tmp_path, ledger_sessions)
    recorder.calls.clear()
    LocalIdentityProvider(tmp_path / "auth", ledger_sessions)._signing_key()
    assert [(n, d) for n, d, _ in recorder.calls] == [
        ("auth", True),
        ("signing.key", False),
        ("accounts.json", False),
    ]


@pytest.mark.parametrize("fail_on", ["folder", "file"])
def test_an_existing_key_that_cannot_be_restricted_is_refused_and_never_deleted(
    tmp_path, ledger_sessions, monkeypatch, fail_on
):
    provider = _existing_install(tmp_path, ledger_sessions)
    before = (provider._key_file.read_bytes(), provider.accounts_file.read_bytes())
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on=fail_on))
    with pytest.raises(InvalidTokenError):
        LocalIdentityProvider(tmp_path / "auth", ledger_sessions)._signing_key()
    assert (provider._key_file.read_bytes(), provider.accounts_file.read_bytes()) == before


@WINDOWS_ONLY
def test_windows_signing_key_file_and_auth_folder_are_for_the_current_user_only(
    tmp_path, ledger_sessions
):
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    provider.add_account("owner@finhive.local", "a-long-enough-password")
    provider._signing_key()
    probe.assert_current_user_only(provider._key_file, directory=False)
    probe.assert_current_user_only(provider._dir, directory=True)
    # a file made later in the folder inherits the one entry
    inherited = probe.access_list(provider.accounts_file)
    assert len(inherited) == 1 and inherited[0].lower().startswith(probe.current_user().lower())


@WINDOWS_ONLY
def test_windows_an_existing_broad_install_is_restricted_on_load(tmp_path, ledger_sessions):
    """S5 (Q92): give Everyone read access to the folder and the files, then start again."""
    provider = _existing_install(tmp_path, ledger_sessions)
    for target, grant in (
        (provider._dir, "*S-1-1-0:(OI)(CI)R"),
        (provider._key_file, "*S-1-1-0:R"),
        (provider.accounts_file, "*S-1-1-0:R"),
    ):
        command = ["icacls", str(target), "/grant", grant]  # noqa: S607 - a test, a system tool
        subprocess.run(command, check=True, capture_output=True)  # noqa: S603
    assert len(probe.access_list(provider._key_file)) > 1  # the loosening took
    LocalIdentityProvider(tmp_path / "auth", ledger_sessions)._signing_key()
    probe.assert_current_user_only(provider._dir, directory=True)
    probe.assert_current_user_only(provider._key_file, directory=False)
    probe.assert_current_user_only(provider.accounts_file, directory=False)
