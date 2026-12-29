"""AES-256-GCM field encryption (ADR-2.3, ADR-2.4, KCH-95).

Covers the crypto primitive in isolation: round trip, the random-IV property
that motivates the separate blind index (KCH-96), and that a tampered blob
or wrong key fails the auth tag rather than decrypting to garbage.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from finhive.db.encryption import (
    IV_LENGTH,
    KEY_LENGTH,
    DecryptionError,
    decrypt_amount,
    decrypt_field,
    decrypt_json,
    encrypt_amount,
    encrypt_field,
    encrypt_json,
)

_KEY = b"\x01" * KEY_LENGTH
_OTHER_KEY = b"\x02" * KEY_LENGTH


def test_round_trip_returns_the_original_plaintext() -> None:
    blob = encrypt_field("Sharma Traders", _KEY)

    assert decrypt_field(blob, _KEY) == "Sharma Traders"


def test_round_trip_preserves_a_financial_value_encoded_as_a_string() -> None:
    blob = encrypt_field("150000", _KEY)

    assert decrypt_field(blob, _KEY) == "150000"


def test_ciphertext_never_contains_the_plaintext() -> None:
    plaintext = "Sharma Traders"
    blob = encrypt_field(plaintext, _KEY)

    assert plaintext.encode("utf-8") not in blob


def test_same_plaintext_encrypts_differently_each_call() -> None:
    """A random IV per call -- equality on `_ct` values must never work
    directly, which is why exact-match filtering needs the separate HMAC
    blind index (KCH-96) rather than comparing ciphertext.
    """
    first = encrypt_field("Sharma Traders", _KEY)
    second = encrypt_field("Sharma Traders", _KEY)

    assert first != second
    assert decrypt_field(first, _KEY) == decrypt_field(second, _KEY)


def test_blob_starts_with_a_96_bit_iv() -> None:
    plaintext = "Sharma Traders"
    blob = encrypt_field(plaintext, _KEY)

    # iv (12) + ciphertext (same length as plaintext) + tag (16)
    expected = IV_LENGTH + len(plaintext.encode()) + 16
    assert len(blob) == expected


def test_tampered_ciphertext_fails_auth_tag() -> None:
    blob = bytearray(encrypt_field("Sharma Traders", _KEY))
    blob[-1] ^= 0xFF  # flip a bit inside the auth tag

    with pytest.raises(DecryptionError):
        decrypt_field(bytes(blob), _KEY)


def test_wrong_key_fails_the_auth_tag() -> None:
    blob = encrypt_field("Sharma Traders", _KEY)

    with pytest.raises(DecryptionError):
        decrypt_field(blob, _OTHER_KEY)


def test_truncated_blob_fails_the_auth_tag() -> None:
    blob = encrypt_field("Sharma Traders", _KEY)

    with pytest.raises(DecryptionError):
        decrypt_field(blob[:-1], _KEY)



@pytest.mark.parametrize("bad_key", [
    os.urandom(16), os.urandom(31), os.urandom(33),
])
def test_encrypt_rejects_non_32_byte_key(bad_key: bytes) -> None:
    with pytest.raises(ValueError):
        encrypt_field("Sharma Traders", bad_key)


@pytest.mark.parametrize("bad_key", [
    os.urandom(16), os.urandom(31), os.urandom(33),
])
def test_decrypt_rejects_non_32_byte_key(bad_key: bytes) -> None:
    blob = encrypt_field("Sharma Traders", _KEY)

    with pytest.raises(ValueError):
        decrypt_field(blob, bad_key)


def test_amount_round_trip_returns_a_decimal() -> None:
    blob = encrypt_amount(Decimal("150000.00"), _KEY)

    assert decrypt_amount(blob, _KEY) == Decimal("150000.00")


@pytest.mark.parametrize("value", [
    Decimal("1"), Decimal("1.0"), Decimal("1.00"),
])
def test_encrypt_amount_canonicalizes(value: Decimal) -> None:
    blob = encrypt_amount(value, _KEY)

    assert decrypt_amount(blob, _KEY) == Decimal("1.00")


def test_encrypt_amount_rounds_half_up_to_two_decimal_places() -> None:
    blob = encrypt_amount(Decimal("1.005"), _KEY)

    assert decrypt_amount(blob, _KEY) == Decimal("1.01")


def test_encrypt_amount_rejects_a_negative_value() -> None:
    with pytest.raises(ValueError):
        encrypt_amount(Decimal("-1"), _KEY)


def test_decrypt_amount_fails_the_auth_tag_on_a_tampered_blob() -> None:
    blob = bytearray(encrypt_amount(Decimal("150000.00"), _KEY))
    blob[-1] ^= 0xFF

    with pytest.raises(DecryptionError):
        decrypt_amount(bytes(blob), _KEY)


# ── encrypt_json / decrypt_json (KCH-98) ────────


def test_json_round_trip_dict() -> None:
    obj = {"amount": "150000.00", "borrower": "Sharma"}
    blob = encrypt_json(obj, _KEY)

    assert decrypt_json(blob, _KEY) == obj


def test_json_round_trip_list() -> None:
    obj = [{"step": 1, "tool": "get_security"}, {"step": 2}]
    blob = encrypt_json(obj, _KEY)

    assert decrypt_json(blob, _KEY) == obj


def test_json_round_trip_nested() -> None:
    obj = {
        "before": {"amount": "50000.00", "status": "active"},
        "after": {"amount": "60000.00", "status": "extended"},
    }
    blob = encrypt_json(obj, _KEY)

    assert decrypt_json(blob, _KEY) == obj


def test_json_ciphertext_never_contains_plaintext() -> None:
    obj = {"borrower": "Sharma Traders", "amount": "150000"}
    blob = encrypt_json(obj, _KEY)

    assert b"Sharma" not in blob
    assert b"150000" not in blob


def test_json_same_object_encrypts_differently_each_call() -> None:
    obj = {"amount": "150000.00"}
    first = encrypt_json(obj, _KEY)
    second = encrypt_json(obj, _KEY)

    assert first != second
    assert decrypt_json(first, _KEY) == decrypt_json(second, _KEY)


def test_json_key_order_is_deterministic() -> None:
    a = encrypt_json({"z": 1, "a": 2}, _KEY)
    b = encrypt_json({"a": 2, "z": 1}, _KEY)

    assert decrypt_json(a, _KEY) == decrypt_json(b, _KEY)


def test_json_tampered_blob_fails_auth_tag() -> None:
    blob = bytearray(encrypt_json({"x": 1}, _KEY))
    blob[-1] ^= 0xFF

    with pytest.raises(DecryptionError):
        decrypt_json(bytes(blob), _KEY)


def test_json_wrong_key_fails_auth_tag() -> None:
    blob = encrypt_json({"x": 1}, _KEY)

    with pytest.raises(DecryptionError):
        decrypt_json(blob, _OTHER_KEY)


def test_json_serializes_decimal_amounts() -> None:
    obj = {
        "amount": Decimal("150000.005"),
        "borrower": "Sharma",
    }
    blob = encrypt_json(obj, _KEY)
    result = decrypt_json(blob, _KEY)

    assert result["amount"] == "150000.01"
    assert result["borrower"] == "Sharma"


def test_json_decimal_quantizes_round_half_up() -> None:
    obj = {"val": Decimal("1.005")}
    blob = encrypt_json(obj, _KEY)

    assert decrypt_json(blob, _KEY)["val"] == "1.01"


def test_json_decimal_nested_in_snapshot() -> None:
    obj = {
        "before": {"amount": Decimal("50000")},
        "after": {"amount": Decimal("60000.10")},
    }
    blob = encrypt_json(obj, _KEY)
    result = decrypt_json(blob, _KEY)

    assert result["before"]["amount"] == "50000.00"
    assert result["after"]["amount"] == "60000.10"


def test_json_rejects_float_at_top_level() -> None:
    with pytest.raises(TypeError, match="float"):
        encrypt_json({"amount": 150000.0}, _KEY)


def test_json_rejects_float_nested_in_dict() -> None:
    obj = {"before": {"amount": 50000.0}}

    with pytest.raises(TypeError, match=r"float.*\.amount"):
        encrypt_json(obj, _KEY)


def test_json_rejects_float_nested_in_list() -> None:
    obj = [{"step": 1}, {"cost": 0.5}]

    with pytest.raises(TypeError, match=r"float.*\.cost"):
        encrypt_json(obj, _KEY)
