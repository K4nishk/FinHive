"""The OWASP coverage table in docs/SECURITY_AND_LEARNINGS.md is checked here (ARB D-19 item 23).

Fails if any of the 30 items is missing, if a row has neither test ids nor a written
Reason, or if a named test id does not exist. "Exists" means pytest's own collection
finds it, never a text search. Run on the real doc, then on mutated copies of it to
show each failure mode is caught.
"""

from __future__ import annotations

import re

from tests.security import coverage_table as ct

DOC_TEXT = ct.DOC.read_text()


def test_every_owasp_item_has_a_real_test_or_a_written_reason():
    assert ct.find_problems(DOC_TEXT) == []


def test_the_table_lists_all_thirty_items_once_each():
    keys = [row.key for row in ct.parse_rows(DOC_TEXT)]
    assert len(ct.EXPECTED_ITEMS) == 30
    assert sorted(keys) == sorted(ct.EXPECTED_ITEMS)


def test_the_check_reads_the_checked_by_column_and_both_forms_occur():
    rows = {r.key: r for r in ct.parse_rows(DOC_TEXT)}
    assert rows["ASI03"].test_ids and rows["LLM09"].reason and not rows["LLM09"].test_ids
    assert any(r.test_ids and r.reason for r in rows.values())  # a partial row says what is missing


def _without_row(text: str, key: str) -> str:
    lines = [ln for ln in text.splitlines() if not re.match(rf"\|\s*{key}\b", ln)]
    assert len(lines) == len(text.splitlines()) - 1
    return "\n".join(lines)


def _replace_checked_by(text: str, key: str, new: str) -> str:
    out = []
    hit = 0
    for line in text.splitlines():
        if re.match(rf"\|\s*{key}\b", line):
            cells = line.rstrip().rstrip("|").rsplit("|", 1)[0]
            line = f"{cells}| {new} |"
            hit += 1
        out.append(line)
    assert hit == 1
    return "\n".join(out)


def test_a_deleted_row_fails():
    problems = ct.find_problems(_without_row(DOC_TEXT, "LLM07"), check_ids=False)
    assert problems == ["LLM07: the row is missing from the coverage table"]
    assert ct.find_problems(_without_row(DOC_TEXT, "API10"), check_ids=False) == [
        "API10: the row is missing from the coverage table"
    ]


def test_a_row_with_neither_tests_nor_a_reason_fails():
    for new in ("", "wave 5", "Reason: later", "see the report"):
        problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "ASI07", new), check_ids=False)
        assert len(problems) == 1 and problems[0].startswith(
            "ASI07: 'Checked by' names no test id"
        ), new


def test_a_named_test_that_does_not_exist_fails():
    ghost = "`tests/security/test_api_owasp.py::test_this_test_was_never_written`"
    problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", ghost))
    assert problems == [
        "API7: pytest does not collect "
        "'tests/security/test_api_owasp.py::test_this_test_was_never_written'"
    ]


def test_a_named_test_in_a_file_that_does_not_exist_fails():
    problems = ct.find_problems(
        _replace_checked_by(DOC_TEXT, "API7", "`tests/security/nope.py::test_x`")
    )
    assert problems == ["API7: test file for 'tests/security/nope.py::test_x' does not exist"]


def test_a_text_match_is_not_enough():
    """A name that appears in the file as a comment or string, but is not a collected
    test, must fail: the check uses collection, not grep."""
    own_name = "test_a_text_match_is_not_enough_helper"  # appears in this file as text only
    node = f"`tests/security/test_owasp_coverage_table.py::{own_name}`"
    problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", node))
    assert len(problems) == 1 and "does not collect" in problems[0]


def test_a_duplicate_or_unknown_row_fails():
    extra = (
        DOC_TEXT
        + "\n| API11 Invented | x | y | z | "
        + "`tests/security/test_api_owasp.py::test_cors_is_off` |\n"
    )
    assert ct.find_problems(extra, check_ids=False) == [
        "API11: not one of the 30 OWASP items"
    ] or "API11: not one of the 30 OWASP items" in ct.find_problems(extra, check_ids=False)


def test_a_table_without_the_checked_by_column_fails():
    stripped = DOC_TEXT.replace(" Checked by |", "", 1)
    assert any("no 'Checked by' column" in p for p in ct.find_problems(stripped, check_ids=False))
