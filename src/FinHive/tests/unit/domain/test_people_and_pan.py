"""Who is the same person, and what a PAN looks like (Q215). Made-up names and PANs."""

from __future__ import annotations

import random
import string
import tracemalloc

import pytest
from finhive_app.domain.entities.person_pan import PersonPan
from finhive_app.domain.services.people import NearNames, distance, person_key
from finhive_app.domain.value_objects.pan import mask_pan, parse_pan


@pytest.mark.parametrize("text", ["ABCPD1234E", " abcpd1234e ", "ABCPD 1234 E"])
def test_a_pan_is_read_in_any_case_and_spacing(text):
    assert parse_pan(text) == "ABCPD1234E"


@pytest.mark.parametrize(
    "text",
    [None, "", "ABCPD1234", "ABCPD12345", "ABCPD1234EE", "ABCD1234E", "1BCPD1234E", "ABCPD-1234-E",
     "ABCPD\u0661234E"],
)
def test_anything_else_is_not_one(text):
    assert parse_pan(text) is None


def test_the_mask_and_the_object_hide_the_middle():
    assert mask_pan("ABCPD1234E") == "ABCxxxxx4E"
    assert "ABCPD1234E" not in repr(PersonPan(1, "made up", "ABCPD1234E"))


def test_the_same_person_ignores_case_and_extra_spaces_only():
    assert person_key("  Ravi   MEHTA ") == person_key("ravi mehta")
    assert person_key("ravi mehta") != person_key("ravi mehtaa")


@pytest.mark.parametrize(
    "typed, found",
    [
        ("ravi mehtaa", "ravi mehta"),  # one letter more
        ("rvi mehta", "ravi mehta"),  # one less
        ("rabi nehta", "ravi mehta"),  # two changed
        ("mehta ravi", "ravi mehta"),  # the words the other way round
        ("ravi sharma", None),
        ("anil", "anik"),
        ("amol", None),  # two letters off in a short name is another name
    ],
)
def test_near_names(typed, found):
    assert NearNames(["ravi mehta", "anik", "deepak rao"]).find(typed) == found


def test_the_nearest_of_two_wins_and_the_distance_is_right():
    assert NearNames(["ravi mehtas", "ravi mehtass"]).find("ravi mehtasss") == "ravi mehtass"
    assert (distance("kitten", "sitting"), distance("", "ab"), distance("a", "a")) == (3, 2, 0)


def test_many_long_names_take_little_memory():
    """One name of 60 letters took 0.6 MB, so 10,000 of them took 6 GB (lane h2)."""
    rng = random.Random(1)  # noqa: S311 - made-up names
    names = ["".join(rng.choices(string.ascii_lowercase, k=60)) for _ in range(200)]
    tracemalloc.start()
    try:
        near = NearNames(names)
        used, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert used < 1_000_000
    assert near.find(names[7][:-1]) == names[7]


def test_the_nearest_name_is_the_one_a_full_comparison_finds():
    rng = random.Random(2)  # noqa: S311 - made-up names
    names = sorted({"".join(rng.choices("abc ", k=rng.randint(1, 11))).strip() for _ in range(300)})
    near = NearNames(names)
    for _ in range(300):
        typed = "".join(rng.choices("abc ", k=rng.randint(1, 11))).strip()
        allowed = 2 if len(typed) >= 8 else 1
        words = [n for n in names if sorted(n.split()) == sorted(typed.split())]
        close = sorted((distance(typed, n), n) for n in names if distance(typed, n) <= allowed)
        expected = words[0] if words else close[0][1] if close else None
        assert near.find(typed) == expected
