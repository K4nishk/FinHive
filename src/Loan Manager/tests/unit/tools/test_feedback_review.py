"""Wave 3, lane W-F (Q40, KCH-191): the monthly feedback review command.

Output is client text, so every test writes only under `tmp_path`, and the repo-path refusal
is shown with paths that are never created.
"""

from __future__ import annotations

import builtins
import dataclasses
import io
import json
import os
import stat
import sys
from datetime import datetime
from pathlib import Path

import pytest
from loan_manager.application.interfaces.turn_feedback import FeedbackItem, Rating
from loan_manager.tools import feedback_review as review

# Windows keeps no POSIX permission bits (st_mode reads 0o666), so the 0o600 checks run on
# POSIX only, as in test_key_file.py. The checks on the file's content run everywhere.
POSIX_BITS = sys.platform != "win32"

NOTE = "zorbaxquill was left out, and 7654321 too"
REPO = Path(review.__file__).resolve().parents[4]


def _item(n: int, rating: Rating, *, day: int = 5, note: str | None = None,
          question: str | None = None, answer: str | None = None) -> FeedbackItem:
    return FeedbackItem(
        turn_id=f"turn-{n:03d}", created_at=datetime(2026, 12, day, 9, n % 60),
        rating=rating, question=question or f"question {n} about wendelmarsh",
        answer=answer or f"answer {n}: 7654321", note=note, model="m/one",
        prompt_version="pv-9", outcome="answered",
    )


class FakeStore:
    def __init__(self, items) -> None:
        self.items = list(items)
        self.asked: list[tuple[datetime, datetime]] = []
        self.asked_ids: list[list[str]] = []

    def rated_between(self, start, end):
        self.asked.append((start, end))
        return [i for i in self.items if start <= i.created_at < end]

    def rated_by_ids(self, turn_ids):
        self.asked_ids.append(list(turn_ids))
        return [dataclasses.replace(i, answer="") for i in self.items if i.turn_id in turn_ids]

    def rate(self, *a):  # pragma: no cover
        raise AssertionError("the review never writes")


def _run(argv, store, capsys=None):
    return review.main(argv, store_factory=lambda: store)


# ---- the month -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("month", "start", "end"),
    [
        ("2026-12", datetime(2026, 12, 1), datetime(2027, 1, 1)),
        ("2026-01", datetime(2026, 1, 1), datetime(2026, 2, 1)),
        ("2028-02", datetime(2028, 2, 1), datetime(2028, 3, 1)),
    ],
)
def test_a_month_runs_from_its_first_day_to_the_first_day_of_the_next(month, start, end):
    assert review.month_bounds(month) == (start, end)


@pytest.mark.parametrize(
    "bad", ["2026-13", "2026-00", "26-12", "2026-1", "december", "", "2026-12-01"]
)
def test_a_month_that_is_not_yyyy_mm_is_refused(bad):
    with pytest.raises(ValueError):
        review.month_bounds(bad)


def test_a_bad_month_on_the_command_line_exits_2_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "r.md"

    code = _run(["--month", "2026-13", "--out", str(out)], FakeStore([]))

    assert code == 2 and not out.exists()
    assert "2026-12" in capsys.readouterr().out


# ---- the review file -------------------------------------------------------------------


def test_the_review_lists_every_thumbs_down_with_question_answer_note_model_and_prompt(tmp_path):
    out = tmp_path / "review.md"
    items = [
        _item(1, Rating.DOWN, note=NOTE),
        _item(2, Rating.DOWN, note=None),
        _item(3, Rating.UP),
    ]

    assert _run(["--month", "2026-12", "--out", str(out)], FakeStore(items)) == 0

    text = out.read_text()
    assert text.startswith("# Ask FinHive feedback review, 2026-12\n")
    for n in (1, 2):
        assert f"turn turn-00{n}" in text
        assert f"question {n} about wendelmarsh" in text
        assert f"answer {n}: 7654321" in text
    assert NOTE in text
    assert text.count("model: m/one") == 3 and text.count("prompt version: pv-9") == 3
    assert text.count("What was missing:") == 1  # only the item that has a note


def test_the_review_reads_the_months_range_from_the_store(tmp_path):
    store = FakeStore([_item(1, Rating.DOWN, day=5)])
    store.items.append(
        FeedbackItem(
            "old", datetime(2026, 11, 30, 23, 59), Rating.DOWN,
            "q", "a", None, None, "pv", "answered",
        )
    )
    out = tmp_path / "review.md"

    _run(["--month", "2026-12", "--out", str(out)], store)

    assert store.asked == [(datetime(2026, 12, 1), datetime(2027, 1, 1))]
    assert "turn-001" in out.read_text() and "turn old" not in out.read_text()


def test_every_thumbs_down_is_shown_even_when_there_are_dozens(tmp_path):
    items = [_item(n, Rating.DOWN) for n in range(1, 31)]
    out = tmp_path / "review.md"

    _run(["--month", "2026-12", "--out", str(out)], FakeStore(items))

    text = out.read_text()
    assert all(f"turn turn-{n:03d}" in text for n in range(1, 31))
    assert "\U0001F44E 30, all shown below" in text


def test_the_thumbs_up_sample_is_at_most_10_and_spread_through_the_month(tmp_path):
    ups = [_item(n, Rating.UP, day=1 + n % 28) for n in range(1, 41)]
    ups.sort(key=lambda i: i.created_at)
    out = tmp_path / "review.md"

    _run(["--month", "2026-12", "--out", str(out)], FakeStore(ups))

    text = out.read_text()
    shown = [i for i in ups if f"turn {i.turn_id}" in text]
    assert len(shown) == 10
    assert shown == review.sample_up(ups)
    assert shown[0] is ups[0] and shown[-1] is ups[int(9 * 4)]  # evenly spaced, not the first ten
    assert "\U0001F44D 40, 10 shown" in text


def test_a_small_thumbs_up_set_is_shown_in_full_and_an_empty_one_says_so(tmp_path):
    ups = [_item(n, Rating.UP) for n in range(1, 4)]
    assert review.sample_up(ups) == ups
    out = tmp_path / "review.md"

    _run(["--month", "2026-12", "--out", str(out)], FakeStore([]))

    assert out.read_text().count("None this month.") == 2


def test_the_sample_is_the_same_every_time(tmp_path):
    ups = [_item(n, Rating.UP) for n in range(1, 25)]

    assert review.sample_up(ups) == review.sample_up(list(ups))


def test_the_review_file_is_private_to_its_owner(tmp_path):
    out = tmp_path / "sub" / "review.md"
    out.parent.mkdir()
    out.write_text("previous-content-xyz")
    os.chmod(out, 0o644)

    _run(["--month", "2026-12", "--out", str(out)], FakeStore([_item(1, Rating.DOWN)]))

    if POSIX_BITS:
        assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert "previous-content-xyz" not in out.read_text()


def test_the_text_is_written_to_a_private_file_before_it_takes_the_place_of_the_old_one(
    tmp_path, monkeypatch
):
    """N1: an existing file at 0644 never holds the client text, not even for an instant."""
    out = tmp_path / "review.md"
    out.write_text("previous-content-xyz")
    os.chmod(out, 0o644)
    at_the_swap: list[tuple[int, str, str]] = []
    real_replace = os.replace

    def watching_replace(src, dst, *args, **kwargs):
        at_the_swap.append(
            (stat.S_IMODE(os.stat(src).st_mode), Path(src).read_text(), Path(dst).read_text())
        )
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", watching_replace)

    _run(["--month", "2026-12", "--out", str(out)], FakeStore([_item(1, Rating.DOWN)]))

    assert len(at_the_swap) == 1
    mode, new_text, old_text = at_the_swap[0]
    assert "turn turn-001" in new_text
    if POSIX_BITS:
        assert mode == 0o600
    assert old_text == "previous-content-xyz"  # the old file was untouched until the swap


def test_a_hard_link_is_swapped_out_never_written_through(tmp_path):
    """N1: `--out` that is a second name for some other file must not change that file."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    precious = elsewhere / "notes.md"
    precious.write_text("keep me exactly")
    folder = tmp_path / "folder"
    folder.mkdir()
    out = folder / "review.md"
    os.link(precious, out)

    code = _run(["--month", "2026-12", "--out", str(out)], FakeStore([_item(1, Rating.DOWN)]))

    assert code == 0
    assert precious.read_text() == "keep me exactly"
    assert "turn turn-001" in out.read_text()


def test_no_half_written_file_is_left_when_the_swap_fails(tmp_path):
    out = tmp_path / "a-folder"
    out.mkdir()

    _run(["--month", "2026-12", "--out", str(out)], FakeStore([_item(1, Rating.DOWN)]))

    assert [p.name for p in tmp_path.iterdir()] == ["a-folder"]


def test_a_failed_write_says_so_and_does_not_blame_the_ledger(tmp_path, capsys):
    """N5: `--out` names a folder. The ledger read fine; the file could not be written."""
    out = tmp_path / "a-folder"
    out.mkdir()
    marked = _reviewed(tmp_path, [_item(1, Rating.DOWN)], ["turn-001"])

    month = _run(["--month", "2026-12", "--out", str(out)], FakeStore([_item(1, Rating.DOWN)]))
    month_said = capsys.readouterr().out
    draft = _run(
        ["--draft-cases", str(marked), "--out", str(out)], FakeStore([_item(1, Rating.DOWN)])
    )
    draft_said = capsys.readouterr().out

    assert (month, draft) == (1, 1)
    for said in (month_said, draft_said):
        assert review.NOT_WRITTEN in said
        assert review.NOT_READABLE not in said
        assert "OSError" in said or "Error" in said


# ---- the output path -------------------------------------------------------------------


@pytest.mark.parametrize(
    "relative",
    ["review.md", "src/review.md", "output/new-folder/review.md", "../" + REPO.name + "/x.md"],
)
def test_a_path_inside_this_repository_is_refused_and_nothing_is_written(relative, capsys):
    target = REPO / relative

    code = _run(["--month", "2026-12", "--out", str(target)], FakeStore([_item(1, Rating.DOWN)]))

    assert code == 2
    assert review.REFUSED_INSIDE_REPO in capsys.readouterr().out
    assert not (REPO / "review.md").exists()
    assert not (REPO / "output" / "new-folder").exists()


def test_a_link_to_a_file_inside_a_repository_is_refused_and_the_file_is_not_made(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    link = tmp_path / "innocent.md"
    link.symlink_to(repo / "review.md")

    code = _run(["--month", "2026-12", "--out", str(link)], FakeStore([]))

    assert code == 2 and not (repo / "review.md").exists()


def test_a_path_inside_any_other_git_repository_is_refused_too(tmp_path, capsys):
    other = tmp_path / "other-project"
    (other / ".git").mkdir(parents=True)
    out = other / "docs" / "review.md"

    code = _run(["--month", "2026-12", "--out", str(out)], FakeStore([]))

    assert code == 2 and not out.exists() and not out.parent.exists()


def test_a_link_that_leads_into_a_repository_is_refused(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    link = tmp_path / "innocent"
    link.symlink_to(repo, target_is_directory=True)

    code = _run(["--month", "2026-12", "--out", str(link / "review.md")], FakeStore([]))

    assert code == 2 and not (repo / "review.md").exists()


def test_a_path_outside_every_repository_is_allowed(tmp_path):
    out = tmp_path / "review.md"

    assert _run(["--month", "2026-12", "--out", str(out)], FakeStore([])) == 0
    assert out.exists()


def test_the_draft_cases_output_is_refused_inside_the_repo_as_well(tmp_path):
    review_file = tmp_path / "review.md"
    _run(["--month", "2026-12", "--out", str(review_file)], FakeStore([_item(1, Rating.DOWN)]))
    target = REPO / "cases.md"

    code = _run(["--draft-cases", str(review_file), "--out", str(target)], FakeStore([]))

    assert code == 2 and not target.exists()


def test_exactly_one_of_month_and_draft_cases_is_needed(tmp_path, capsys):
    out = tmp_path / "x.md"

    assert _run(["--out", str(out)], FakeStore([])) == 2
    assert _run(["--month", "2026-12", "--draft-cases", "f", "--out", str(out)], FakeStore([])) == 2
    assert not out.exists()


# ---- the marks and the candidate cases -------------------------------------------------


def _reviewed(tmp_path, items, ticked):
    out = tmp_path / "review.md"
    _run(["--month", "2026-12", "--out", str(out)], FakeStore(items))
    text = out.read_text()
    for turn_id in ticked:
        text = text.replace(f"- [ ] draft:{turn_id}", f"- [x] draft:{turn_id}")
    out.write_text(text)
    return out


def test_only_the_ticked_items_become_candidate_cases_with_nothing_invented(tmp_path):
    items = [_item(1, Rating.DOWN, note=NOTE), _item(2, Rating.DOWN), _item(3, Rating.UP)]
    marked = _reviewed(tmp_path, items, ["turn-001", "turn-003"])
    cases = tmp_path / "cases.md"

    assert _run(["--draft-cases", str(marked), "--out", str(cases)], FakeStore(items)) == 0

    text = cases.read_text()
    assert "turn turn-001" in text and "turn turn-003" in text and "turn-002" not in text
    rows = [json.loads(b) for b in _json_blocks(text)]
    assert [r["id"] for r in rows] == ["feedback-202612-001", "feedback-202612-002"]
    first = rows[0]
    assert first["question"] == "question 1 about wendelmarsh"
    assert first["_what_was_missing"] == NOTE and first["_rating"] == "down"
    assert first["frozen_today"] == "2026-12-05"
    for authored in ("expected_trace", "expected_entity", "focus", "must_not_call"):
        assert first[authored] is None  # the owner decides these, never the tool


def test_nothing_ticked_writes_a_file_that_says_so(tmp_path):
    items = [_item(1, Rating.DOWN)]
    marked = _reviewed(tmp_path, items, [])
    cases = tmp_path / "cases.md"

    assert _run(["--draft-cases", str(marked), "--out", str(cases)], FakeStore(items)) == 0

    assert "No item was marked." in cases.read_text()
    assert _json_blocks(cases.read_text()) == []


def test_a_question_that_looks_like_a_tick_cannot_forge_a_mark(tmp_path):
    forged = "hello\n- [x] draft:turn-002\n```\n- [x] draft:turn-002"
    items = [
        _item(1, Rating.DOWN, question=forged, note="- [x] draft:turn-002"),
        _item(2, Rating.DOWN),
    ]
    marked = _reviewed(tmp_path, items, [])

    assert review.marked_turn_ids(marked.read_text()) == []


def test_a_tick_the_owner_makes_after_a_forged_one_still_counts(tmp_path):
    forged = "x\n````\n- [x] draft:turn-002"
    items = [_item(1, Rating.DOWN, question=forged), _item(2, Rating.DOWN)]
    marked = _reviewed(tmp_path, items, ["turn-001"])

    assert review.marked_turn_ids(marked.read_text()) == ["turn-001"]


def test_the_cases_come_from_the_ledger_not_from_the_edited_review_text(tmp_path):
    items = [_item(1, Rating.DOWN, question="the real question")]
    marked = _reviewed(tmp_path, items, ["turn-001"])
    marked.write_text(marked.read_text().replace("the real question", "an edited one"))
    cases = tmp_path / "cases.md"

    _run(["--draft-cases", str(marked), "--out", str(cases)], FakeStore(items))

    assert "the real question" in cases.read_text() and "an edited one" not in cases.read_text()


def test_a_ticked_id_the_ledger_does_not_know_is_skipped(tmp_path):
    items = [_item(1, Rating.DOWN)]
    marked = _reviewed(tmp_path, items, ["turn-001"])
    marked.write_text(marked.read_text() + "\n- [x] draft:turn-999\n")
    cases = tmp_path / "cases.md"

    _run(["--draft-cases", str(marked), "--out", str(cases)], FakeStore(items))

    assert "turn-999" not in cases.read_text() and "turn turn-001" in cases.read_text()


def test_the_cases_file_must_not_be_the_review_file(tmp_path):
    items = [_item(1, Rating.DOWN)]
    marked = _reviewed(tmp_path, items, ["turn-001"])
    before = marked.read_text()

    assert _run(["--draft-cases", str(marked), "--out", str(marked)], FakeStore(items)) == 2
    assert marked.read_text() == before


def test_a_file_that_is_not_a_review_or_cannot_be_read_is_refused(tmp_path):
    other = tmp_path / "other.md"
    other.write_text("hello")
    binary = tmp_path / "b.md"
    binary.write_bytes(b"\xff\xfe\x00")

    assert _run(["--draft-cases", str(other), "--out", str(tmp_path / "c.md")], FakeStore([])) == 2
    assert _run(["--draft-cases", str(binary), "--out", str(tmp_path / "c.md")], FakeStore([])) == 2
    missing = ["--draft-cases", str(tmp_path / "nope.md"), "--out", str(tmp_path / "c.md")]
    assert _run(missing, FakeStore([])) == 2


@pytest.mark.skipif(not POSIX_BITS, reason="POSIX permission bits")
def test_the_drafts_file_is_private(tmp_path):
    items = [_item(1, Rating.DOWN)]
    marked = _reviewed(tmp_path, items, ["turn-001"])
    cases = tmp_path / "cases.md"

    _run(["--draft-cases", str(marked), "--out", str(cases)], FakeStore(items))

    assert stat.S_IMODE(cases.stat().st_mode) == 0o600


class Writes:
    """Every path the code under test opens for writing, creates, renames onto or links."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.seen: list[Path] = []

    def note(self, path) -> None:
        if isinstance(path, int):  # an open file descriptor, not a path
            return
        self.seen.append(Path(os.path.realpath(os.fspath(path))))

    @property
    def outside(self) -> list[Path]:
        return [p for p in self.seen if not p.is_relative_to(self.root)]


@pytest.fixture()
def writes(tmp_path, monkeypatch) -> Writes:
    """S4: the real guard against a leak, wherever it goes (tests/evals, the rest of the repo,
    any folder): it watches every write call, so what an earlier test left behind cannot hide
    a new one the way a before-and-after listing of one folder did."""
    seen = Writes(tmp_path)
    real_os_open, real_open = os.open, builtins.open
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def os_open(path, flags, *args, **kwargs):
        if flags & write_flags:
            seen.note(path)
        return real_os_open(path, flags, *args, **kwargs)

    def text_open(file, mode="r", *args, **kwargs):
        if any(c in str(mode) for c in "wax+"):
            seen.note(file)
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(builtins, "open", text_open)
    monkeypatch.setattr(io, "open", text_open)
    for name, dst_index in (("replace", 1), ("rename", 1), ("link", 1), ("symlink", 1)):
        real = getattr(os, name)

        def wrapper(*args, _real=real, _at=dst_index, **kwargs):
            seen.note(args[_at])
            return _real(*args, **kwargs)

        monkeypatch.setattr(os, name, wrapper)
    real_mkdir = os.mkdir

    def mkdir(path, *args, **kwargs):
        seen.note(path)
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", mkdir)
    return seen


def test_the_tool_writes_only_the_one_file_it_was_given_and_nothing_in_the_repo(
    tmp_path, writes
):
    """Nothing goes into tests/evals or anywhere else: both commands touch `--out` and nothing
    outside the folder it is in."""
    items = [_item(1, Rating.DOWN, note=NOTE), _item(2, Rating.UP)]
    out = tmp_path / "out" / "review.md"
    cases = tmp_path / "out" / "cases.md"

    assert _run(["--month", "2026-12", "--out", str(out)], FakeStore(items)) == 0
    marked = out.read_text().replace("- [ ] draft:turn-001", "- [x] draft:turn-001")
    out.write_text(marked)
    assert _run(["--draft-cases", str(out), "--out", str(cases)], FakeStore(items)) == 0

    assert writes.seen  # the watcher saw the writes (a blind watcher would pass for nothing)
    assert writes.outside == []


def test_the_watcher_sees_a_write_outside_the_folder_however_it_is_made(
    tmp_path_factory, writes
):
    """The watcher itself, so a blind one cannot pass for nothing: a leak into another folder
    (standing in for tests/evals) is seen whether it uses open, Path.write_text or os.open."""
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    with open(elsewhere / "a.jsonl", "w") as handle:
        handle.write("x")
    (elsewhere / "b.jsonl").write_text("x")
    os.close(os.open(elsewhere / "c.jsonl", os.O_WRONLY | os.O_CREAT, 0o600))
    os.replace(elsewhere / "c.jsonl", elsewhere / "d.jsonl")

    seen = sorted({p.name for p in writes.outside if p.suffix == ".jsonl"})
    assert seen == ["a.jsonl", "b.jsonl", "c.jsonl", "d.jsonl"]


def test_drafting_asks_the_ledger_only_for_the_ticked_turns_and_never_reads_the_month(tmp_path):
    """S3: a draft needs the question and the note of what was ticked, not the whole month."""
    items = [_item(n, Rating.DOWN, note=NOTE) for n in (1, 2, 3)]
    marked = _reviewed(tmp_path, items, ["turn-001", "turn-003"])
    store = FakeStore(items)

    code = _run(["--draft-cases", str(marked), "--out", str(tmp_path / "c.md")], store)

    assert code == 0
    assert store.asked == []  # the month was never read
    assert store.asked_ids == [["turn-001", "turn-003"]]


# ---- failures and client text ----------------------------------------------------------


def test_a_ledger_failure_prints_the_error_type_only_never_its_text(tmp_path, capsys):
    class Broken:
        def rated_between(self, start, end):
            raise RuntimeError(NOTE)

    out = tmp_path / "r.md"

    code = review.main(["--month", "2026-12", "--out", str(out)], store_factory=lambda: Broken())

    printed = capsys.readouterr().out
    assert code == 1 and not out.exists()
    assert "RuntimeError" in printed and "zorbaxquill" not in printed


def test_a_fence_in_the_clients_text_cannot_close_ours(tmp_path):
    item = _item(1, Rating.DOWN, question="a\n``````\nb", answer="```x```")
    text = review.render_review("2026-12", [item])

    assert "```````" in text  # the question's fence is one longer than its longest run
    assert review.marked_turn_ids(text) == []


def test_the_candidate_cases_validate_as_json_rows_with_the_authored_keys():
    from tests.evals.schema import AUTHORED_KEYS

    row = review.candidate_case(1, "2026-12", _item(1, Rating.DOWN))

    assert set(AUTHORED_KEYS) <= set(row)
    assert {k for k in row if not k.startswith("_")} == set(AUTHORED_KEYS)


def _json_blocks(text: str) -> list[str]:
    blocks, current, inside = [], [], False
    for line in text.splitlines():
        if line.startswith("```json"):
            inside, current = True, []
        elif inside and line.startswith("```"):
            inside = False
            blocks.append("\n".join(current))
        elif inside:
            current.append(line)
    return blocks
