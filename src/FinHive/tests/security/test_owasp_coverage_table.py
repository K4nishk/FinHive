"""The OWASP coverage table in docs/SECURITY_AND_LEARNINGS.md is checked here (ARB D-19 item 23).

Fails if any of the 40 items (LLM01-10, ASI01-10, API1-10 and the web app's A01-10) is
missing, if a row has neither test ids nor a written
Reason (naming a wave or a ticket), or if a named test does not PASS when pytest runs it:
a skip, a runtime skip, an xfail, a failure, a file pytest never collects and an id that
does not exist all fail. Strict `test_gap_*` xfails may only sit after "Open gaps:".
Run on the real doc, then on mutated copies of it to show each failure mode is caught.
"""

from __future__ import annotations

import re
import subprocess

from tests.security import coverage_table as ct

DOC_TEXT = ct.DOC.read_text()


def test_every_owasp_item_has_a_real_test_or_a_written_reason():
    assert ct.find_problems(DOC_TEXT) == []


def test_every_named_test_really_ran_and_passed_and_every_gap_is_an_xfail():
    rows = ct.parse_rows(DOC_TEXT)
    ct.find_problems(DOC_TEXT)  # fills the result cache
    named = [i for r in rows for i in r.test_ids]
    gaps = [i for r in rows for i in r.gap_ids]
    assert len(named) > 60 and gaps == []  # lane P closed lane K's five gaps (wave 2)
    assert all(set(ct._RESULTS[i]) == {"passed"} for i in named)
    assert all(set(ct._RESULTS[i]) == {"xfail"} for i in gaps)


def test_a_run_that_stalls_reports_where_it_stopped(monkeypatch):
    """#136: on Windows one run of the named tests stalled, and the log showed only the timeout."""
    node = "tests/security/test_gap_fixture.py::test_stall_probe"
    calls: list[list[str]] = []

    def stalling_run(cmd, **kwargs):
        calls.append(cmd)
        if "--collect-only" in cmd:
            return subprocess.CompletedProcess(cmd, 0, f"{node}\n", "")
        raise subprocess.TimeoutExpired(
            cmd,
            kwargs["timeout"],
            output=f"{node} ".encode(),
            stderr=b'Thread 0x01 (most recent call first):\n  File "probe.py", line 9 in wait\n',
        )

    monkeypatch.setattr(ct.subprocess, "run", stalling_run)
    monkeypatch.setattr(ct, "_RESULTS", {})

    error = ct.run_node_ids([node])

    assert "did not finish within 900 s" in error
    assert node in error and 'File "probe.py", line 9 in wait' in error
    assert "-v" in calls[-1] and "faulthandler_timeout=300" in calls[-1]


def test_the_table_lists_all_forty_items_once_each():
    keys = [row.key for row in ct.parse_rows(DOC_TEXT)]
    assert len(ct.EXPECTED_ITEMS) == 40
    assert sorted(keys) == sorted(ct.EXPECTED_ITEMS)
    assert [k for k in ct.EXPECTED_ITEMS if k.startswith("A") and k[1].isdigit()] == [
        f"A{n:02d}" for n in range(1, 11)
    ]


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
            "ASI07: 'Checked by' names no passing test id"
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
        _replace_checked_by(DOC_TEXT, "API7", "`tests/security/test_nope.py::test_x`")
    )
    assert problems == ["API7: test file for 'tests/security/test_nope.py::test_x' does not exist"]


def test_a_skipped_test_does_not_count():
    live = "tests/unit/infrastructure/llm/test_openrouter_live.py"
    node = f"`{live}::test_live_call_returns_completion_through_same_port`"
    problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", node))
    assert len(problems) == 1 and "must pass; it ran as ['skipped']" in problems[0]


def test_an_xfail_counts_only_as_a_labelled_open_gap():
    gap = "tests/security/test_gap_fixture.py::test_gap_fixture_that_stays_open"
    plain = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", f"`{gap}`"))
    assert any("is a gap test; list it after 'Open gaps:'" in p for p in plain)
    assert any("must pass; it ran as ['xfail']" in p for p in plain)
    only_gap = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", f"Open gaps: `{gap}`"))
    assert only_gap == [  # a gap is not coverage: the row still has no passing test
        "API7: 'Checked by' names no passing test id and gives no written Reason "
        "(at least 25 characters naming 'wave N', a KCH- or a # ticket)"
    ]


def test_a_gap_that_now_passes_must_leave_the_open_gaps_list():
    ok = "tests/security/test_api_owasp.py::test_cors_is_off"
    covered = "tests/security/test_api_owasp.py::test_debug_is_off_and_docs_sit_under_api"
    cell = f"`{covered}` Open gaps: `{ok}`"
    problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", cell))
    assert any("is under 'Open gaps:' but is not a test_gap_*" in p for p in problems)
    assert any("gap '" in p and "must be a strict xfail" in p for p in problems)


def test_a_file_pytest_never_collects_does_not_count():
    for bad in (
        "tests/security/api_guards.py::test_x",
        "tests/security/probe_never_run.py::test_x",
        "docs/test_thing.py::test_x",
    ):
        problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", f"`{bad}`"))
        assert any("pytest never runs it" in p for p in problems), bad


def test_the_checker_cannot_name_itself():
    node = "`tests/security/test_owasp_coverage_table.py::test_a_deleted_row_fails`"
    problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", node), check_ids=False)
    assert any("is the checker itself" in p for p in problems)


def test_a_reason_must_name_a_wave_or_a_ticket():
    for new in (
        "Reason: it is not really needed for this project at all",
        "Reason: the owner said it is fine and we will look at it much later",
    ):
        problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "ASI07", new), check_ids=False)
        assert len(problems) == 1 and "naming 'wave N'" in problems[0], new
    for good in (
        "Reason: not applicable until wave 5, the web app",
        "Reason: deferred, see KCH-159 for it",
        "Reason: tracked in #74 and not built here",
    ):
        assert ct.find_problems(_replace_checked_by(DOC_TEXT, "ASI07", good), check_ids=False) == []


def test_a_text_match_is_not_enough():
    """A function that exists in a test file but is not a collected test (a helper) must
    fail: the check runs pytest, it does not grep."""
    node = "`tests/security/test_api_owasp.py::_real_app`"
    problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "API7", node))
    assert problems == [
        "API7: pytest does not collect 'tests/security/test_api_owasp.py::_real_app'"
    ]


def test_a_duplicate_or_unknown_row_fails():
    extra = (
        DOC_TEXT
        + "\n| API11 Invented | x | y | z | "
        + "`tests/security/test_api_owasp.py::test_cors_is_off` |\n"
    )
    assert ct.find_problems(extra, check_ids=False) == [
        "API11: not one of the 40 OWASP items"
    ] or "API11: not one of the 40 OWASP items" in ct.find_problems(extra, check_ids=False)
    node = "`tests/security/test_api_owasp.py::test_cors_is_off`"
    web = DOC_TEXT + f"\n| A11 Invented | x | y | z | {node} |\n"
    assert "A11" not in "".join(r.key for r in ct.parse_rows(web))  # not read as a row at all


def test_a_table_without_the_checked_by_column_fails():
    stripped = DOC_TEXT.replace(" Checked by |", "", 1)
    assert any("no 'Checked by' column" in p for p in ct.find_problems(stripped, check_ids=False))


# --- the web app's table, A01 to A10 (wave 4b, lane W-SEC) --------------------------------


def test_the_web_table_has_a_row_for_each_of_a01_to_a10_and_each_has_a_test_or_a_reason():
    rows = {r.key: r for r in ct.parse_rows(DOC_TEXT) if r.key in ct.WEB_ITEMS}
    assert sorted(rows) == [f"A{n:02d}" for n in range(1, 11)]
    for key, row in rows.items():
        assert row.test_ids or row.reason, key
    # every row but the ones that are partly a written reason names real tests
    assert all(len(row.test_ids) >= 3 for row in rows.values())


def test_a_deleted_web_row_fails():
    for key in ("A01", "A05", "A09", "A10"):
        assert ct.find_problems(_without_row(DOC_TEXT, key), check_ids=False) == [
            f"{key}: the row is missing from the coverage table"
        ]


def test_a_web_row_with_neither_tests_nor_a_reason_fails():
    for new in ("", "wave 4b", "Reason: later", "see the report"):
        problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "A03", new), check_ids=False)
        assert len(problems) == 1 and problems[0].startswith(
            "A03: 'Checked by' names no passing test id"
        ), new


def test_a_web_row_naming_a_test_that_does_not_exist_fails():
    ghost = "`tests/security/test_web_sinks.py::test_this_test_was_never_written`"
    assert ct.find_problems(_replace_checked_by(DOC_TEXT, "A05", ghost)) == [
        "A05: pytest does not collect "
        "'tests/security/test_web_sinks.py::test_this_test_was_never_written'"
    ]
    assert ct.find_problems(
        _replace_checked_by(DOC_TEXT, "A05", "`tests/security/test_no_such_file.py::test_x`")
    ) == ["A05: test file for 'tests/security/test_no_such_file.py::test_x' does not exist"]


def test_a_web_row_naming_a_test_that_skips_fails():
    live = "tests/unit/infrastructure/llm/test_openrouter_live.py"
    node = f"`{live}::test_live_call_returns_completion_through_same_port`"
    problems = ct.find_problems(_replace_checked_by(DOC_TEXT, "A09", node))
    assert len(problems) == 1 and "A09: " in problems[0]
    assert "must pass; it ran as ['skipped']" in problems[0]


def test_the_web_table_names_no_test_that_skips_on_a_platform():
    """Lane rule 19: #149 failed on Windows because the table named a test that skips there."""
    assert ct.platform_skip_problems(DOC_TEXT) == []


def test_the_platform_skip_check_finds_a_skipif_a_runtime_skip_and_a_platform_mark():
    skipif = (
        "tests/unit/infrastructure/auth/test_local_provider.py"
        "::test_signing_key_and_stores_are_owner_only"
    )
    runtime = (
        "tests/security/test_api_owasp.py"
        "::test_the_connection_spy_skips_only_the_connect_inside_socketpair"
    )
    for node, expected in (
        (skipif, "has a platform condition on it"),
        (runtime, "can skip at run time (skip)"),
    ):
        problems = ct.platform_skip_problems(_replace_checked_by(DOC_TEXT, "A05", f"`{node}`"))
        assert problems == [f"A05: '{node}' {expected}"], node
    # a skip in a row of an older table is not this check's business
    older = _replace_checked_by(DOC_TEXT, "API7", f"`{skipif}`")
    assert ct.platform_skip_problems(older) == []
    assert ct.platform_skip_problems(older, keys=("API7",)) != []


def test_the_platform_skip_check_follows_an_alias_and_a_named_condition():
    """Review S1: the repo writes a platform skip as a named mark or a named constant, never
    as the bare `sys.platform` text, so the check must resolve the name to its assignment."""
    for node in (
        "tests/unit/infrastructure/test_windows_acl.py"
        "::test_windows_a_second_restriction_changes_nothing",  # @WINDOWS_ONLY
        "tests/unit/infrastructure/test_windows_acl.py"
        "::test_off_windows_it_does_nothing_and_says_so",  # @NOT_WINDOWS
        "tests/unit/tools/test_feedback_review.py"
        "::test_the_drafts_file_is_private",  # @pytest.mark.skipif(not POSIX_BITS, ...)
    ):
        problems = ct.platform_skip_problems(_replace_checked_by(DOC_TEXT, "A05", f"`{node}`"))
        assert problems == [f"A05: '{node}' has a platform condition on it"], node
