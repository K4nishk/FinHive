"""Generated passwords and passphrases (lane W-ACCT, decisions Q135 and Q149).

- The default password: 5 words from the EFF long word list (7776 words, about 12.9 bits each,
  so about 64.6 bits) joined by `.`.
- The option: 24 characters from a 72-character alphabet (about 148 bits).
- The key backup's passphrase: 6 words (about 77.5 bits), shown once.

Every pick is `secrets.choice`: the operating system's secure random source. The list is bundled
next to this module (`wordlists/`, with its licence) and read once per process. Nothing here logs
or keeps a generated value.
"""

from __future__ import annotations

import secrets
import string
from functools import lru_cache
from pathlib import Path

SEPARATOR = "."  # not "-": four listed words hold one (t-shirt, yo-yo, drop-down, felt-tip)
PASSWORD_WORDS = 5
BACKUP_WORDS = 6
RANDOM_LENGTH = 24
# Letters, digits and symbols that need no quoting in a password manager or a shell.
RANDOM_ALPHABET = string.ascii_letters + string.digits + "!#%*+=?@^_"
KINDS = ("words", "random")

_LIST = Path(__file__).parent / "wordlists" / "eff_large_wordlist.txt"


@lru_cache(maxsize=1)
def _words() -> tuple[str, ...]:
    lines = _LIST.read_text(encoding="ascii").splitlines()
    found = tuple(line.split("\t", 1)[1].strip() for line in lines if line.strip())
    if len(found) != 7776 or len(set(found)) != 7776:  # a damaged bundle must not weaken them
        raise RuntimeError("the bundled word list is damaged")
    return found


def words() -> list[str]:
    return list(_words())


def _pick_words(count: int) -> str:
    listed = _words()
    return SEPARATOR.join(secrets.choice(listed) for _ in range(count))


def generate_password(kind: str = "words") -> str:
    """A new password: `words` (default) or `random`. Raises ValueError for any other kind."""
    if kind == "words":
        return _pick_words(PASSWORD_WORDS)
    if kind == "random":
        return "".join(secrets.choice(RANDOM_ALPHABET) for _ in range(RANDOM_LENGTH))
    raise ValueError("unknown password kind")


def is_generated(text: str) -> bool:
    """True when `text` has the shape `generate_password` makes, of either kind."""
    parts = text.split(SEPARATOR)
    if len(parts) == PASSWORD_WORDS and set(parts) <= set(_words()):
        return True
    return len(text) == RANDOM_LENGTH and set(text) <= set(RANDOM_ALPHABET)


def generate_backup_passphrase() -> str:
    return _pick_words(BACKUP_WORDS)
