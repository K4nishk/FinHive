"""Lane W-ACCT, decision Q135: generated passwords and passphrases.

Default: 5 random words from the EFF long word list (bundled, with its licence) and a separator.
Option: a 24-character random password. The key backup's passphrase is 6 words (Q149). Every
choice comes from `secrets` (the operating system's secure random source), never `random`.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from finhive_app.infrastructure.auth import passphrase
from finhive_app.infrastructure.auth.local_provider import MIN_PASSWORD_LENGTH

WORDS_SHA256 = "addd35536511597a02fa0a9ff1e5284677b8883b83e986e43f15a3db996b903e"


def test_the_eff_long_list_is_bundled_unmodified_with_its_licence():
    folder = Path(passphrase.__file__).parent / "wordlists"
    data = (folder / "eff_large_wordlist.txt").read_bytes()
    assert hashlib.sha256(data).hexdigest() == WORDS_SHA256
    licence = (folder / "LICENSE-EFF.txt").read_text(encoding="utf-8")
    assert "Electronic Frontier Foundation" in licence
    assert "CC BY 3.0 US" in licence


def test_git_never_changes_the_word_lists_line_endings():
    # The hash above is of the bytes in git. On Windows, git's core.autocrlf turns LF into CRLF at
    # checkout unless .gitattributes marks the file -text (CI run 49735593607, 2026-12-16: the
    # Windows job failed the hash test). Asked of git itself, so it holds on every platform.
    git = shutil.which("git")
    assert git, "git is needed to read .gitattributes"
    folder = Path(passphrase.__file__).parent / "wordlists"
    answer = subprocess.run(  # noqa: S603 (fixed git arguments, no input)
        [git, "check-attr", "text", "--", "eff_large_wordlist.txt", "LICENSE-EFF.txt"],
        cwd=folder,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert answer.count(": text: unset") == 2, answer


def test_the_word_list_has_7776_distinct_words():
    words = passphrase.words()
    assert len(words) == 7776 == len(set(words))
    assert all(re.fullmatch(r"[a-z]+(-[a-z]+)?", w) for w in words)
    assert not any(passphrase.SEPARATOR in w for w in words)  # a password splits back into 5


def test_the_default_password_is_five_listed_words_joined_by_the_separator():
    value = passphrase.generate_password()
    parts = value.split(passphrase.SEPARATOR)
    assert len(parts) == 5
    assert set(parts) <= set(passphrase.words())
    assert len(value) >= MIN_PASSWORD_LENGTH


def test_the_random_option_is_24_characters_from_its_alphabet():
    value = passphrase.generate_password("random")
    assert len(value) == 24
    assert set(value) <= set(passphrase.RANDOM_ALPHABET)
    assert len(set(passphrase.RANDOM_ALPHABET)) >= 64


def test_the_key_backup_passphrase_is_six_words():
    value = passphrase.generate_backup_passphrase()
    assert len(value.split(passphrase.SEPARATOR)) == 6
    assert set(value.split(passphrase.SEPARATOR)) <= set(passphrase.words())


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        passphrase.generate_password("pin")


def test_every_choice_comes_from_secrets(monkeypatch):
    picks: list[int] = []

    def choice(seq):
        picks.append(len(seq))
        return seq[0]

    monkeypatch.setattr(passphrase.secrets, "choice", choice)
    assert passphrase.generate_password() == ".".join(["abacus"] * 5)
    assert passphrase.generate_password("random") == passphrase.RANDOM_ALPHABET[0] * 24
    assert picks == [7776] * 5 + [len(passphrase.RANDOM_ALPHABET)] * 24


def test_the_module_never_imports_random():
    source = Path(passphrase.__file__).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import random|from random)", source, re.M)


def test_two_passwords_differ():
    assert len({passphrase.generate_password() for _ in range(20)}) == 20


@pytest.mark.parametrize("kind", passphrase.KINDS)
def test_a_generated_password_is_recognised(kind):
    for _ in range(50):
        assert passphrase.is_generated(passphrase.generate_password(kind))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "abacus.abacus.abacus.abacus",
        ".".join(["abacus"] * 6),
        "abacus.abacus.abacus.abacus.notlistedword",
        "Abacus.abacus.abacus.abacus.abacus",
        " abacus.abacus.abacus.abacus.abacus",
        "abacus abacus abacus abacus abacus",
        "a" * 23,
        "a" * 25,
        "a" * 23 + "\n",
        "a" * 23 + "\u00e9",
        "a" * 23 + "-",
    ],
)
def test_anything_else_is_not(text):
    assert passphrase.is_generated(text) is False
