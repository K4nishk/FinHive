"""Lane W-ACCT (Q141): the web sign-in key rotates with the master key.

`rotate_signing_key` writes a new `signing.key` in one step, uses it at once, and ends every web
session: tokens signed with the old key stop working and every refresh token is deleted.
"""

from __future__ import annotations

import logging
import secrets

import pytest
from loan_manager.application.interfaces.identity import InvalidTokenError
from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider

OWNER = "owner@finhive.local"
BOOKKEEPER = "bookkeeper@finhive.local"


@pytest.fixture
def setup(tmp_path, ledger_sessions):
    p = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    passwords = {OWNER: secrets.token_urlsafe(16), BOOKKEEPER: secrets.token_urlsafe(16)}
    for email, pw in passwords.items():
        p.add_account(email, pw)
    return p, passwords


def test_rotation_writes_a_new_key_and_old_tokens_stop(setup):
    provider, passwords = setup
    owner = provider.sign_in(OWNER, passwords[OWNER])
    keeper = provider.sign_in(BOOKKEEPER, passwords[BOOKKEEPER])
    before = provider._key_file.read_text(encoding="utf-8")
    provider.rotate_signing_key()
    after = provider._key_file.read_text(encoding="utf-8")
    assert after != before and len(bytes.fromhex(after.strip())) == 32
    for tokens in (owner, keeper):
        with pytest.raises(InvalidTokenError):
            provider.verify(tokens.access_token)
        with pytest.raises(InvalidTokenError):
            provider.refresh(tokens.refresh_token)
    fresh = provider.sign_in(OWNER, passwords[OWNER])
    assert provider.verify(fresh.access_token).email == OWNER


def test_a_second_provider_on_the_same_folder_reads_the_new_key(setup, tmp_path, ledger_sessions):
    provider, passwords = setup
    provider.sign_in(OWNER, passwords[OWNER])
    provider.rotate_signing_key()
    token = provider.sign_in(OWNER, passwords[OWNER]).access_token
    again = LocalIdentityProvider(tmp_path / "auth", ledger_sessions)
    assert again.verify(token).email == OWNER


def test_the_key_never_reaches_the_log(setup, caplog):
    provider, _ = setup
    caplog.set_level(logging.DEBUG)
    provider.rotate_signing_key()
    key = provider._key_file.read_text(encoding="utf-8").strip()
    assert "sign-in key rotated" in caplog.text
    assert key not in caplog.text
