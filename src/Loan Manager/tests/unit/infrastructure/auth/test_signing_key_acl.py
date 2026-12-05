"""The local provider's signing key and its folder are restricted to the current Windows user
(#105, decision Q18). The recording stand-in and the Windows tests are in
tests/unit/infrastructure/test_windows_acl.py; these run on every platform except the last."""

from __future__ import annotations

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


def test_the_signing_key_folder_is_restricted_first_and_the_key_file_after(
    tmp_path, ledger_sessions, recorder
):
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    provider._signing_key()
    # once when the folder is made, once more right before the key is written (the folder may
    # be an old one); both before any key byte exists; the file last
    assert recorder.calls == [
        ("auth", True, []),
        ("auth", True, []),
        ("signing.key", False, True),
    ]
    assert [p.name for p in (tmp_path / "auth").iterdir()] == ["signing.key"]


def test_a_signing_key_that_cannot_be_restricted_is_removed_and_logged_without_a_path(
    tmp_path, ledger_sessions, monkeypatch, caplog
):
    monkeypatch.setattr(windows_acl, "restrict_to_current_user", Recorder(fail_on="file"))
    provider = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    with pytest.raises(InvalidTokenError):
        provider._signing_key()
    assert not (tmp_path / "auth" / "signing.key").exists()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "could not be restricted" in logged and str(tmp_path) not in logged


def test_a_signing_key_folder_that_cannot_be_restricted_is_not_left_behind(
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
