"""The monthly feedback review (wave 3, lane W-F; decision Q40, KCH-191).

    python -m loan_manager.tools.feedback_review --month 2026-12 --out ~/review-2026-12.md
    python -m loan_manager.tools.feedback_review --draft-cases ~/review-2026-12.md --out ~/cases.md

The first form writes a local Markdown file: every thumbs down of the month with its question,
answer, note, model and prompt version, plus a sample of up to 10 thumbs up. Each item carries a
mark line, `- [ ] draft:<turn id>`. The owner changes the ones worth an eval case to `- [x]`.

The second form reads those marks and writes CANDIDATE eval cases to a separate file for the
owner's approval. Only the marks are read from the review file; the question and the note come
again from the ledger by turn id, so text a client typed into a question can never forge a
mark. Nothing is ever written into `tests/evals/`.

NPI: both files hold client text (questions, answers and notes name borrowers and amounts).
So the output path must be OUTSIDE any git repository (a path inside one is refused, and
nothing is written), the file is made readable by its owner only, and this module never puts
the text on a log line or in an error: failures print a fixed sentence.

Exit codes: 0 done, 2 refused or bad arguments, 1 the ledger could not be read.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from loan_manager.application.interfaces.turn_feedback import (
    FeedbackItem,
    Rating,
    TurnFeedbackStore,
)

MAX_UP_SAMPLE = 10
MARK = re.compile(r"^- \[(?P<box>[ xX])\] draft:(?P<turn>[A-Za-z0-9_-]{1,36})\s*$")
_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
THUMBS_UP = "\U0001F44D"
THUMBS_DOWN = "\U0001F44E"

REFUSED_INSIDE_REPO = (
    "Refused: the output path is inside a git repository. Choose a folder outside it."
)
NOT_READABLE = "The feedback could not be read from the ledger."
NOT_WRITTEN = "The output file could not be written."


class RefusedPathError(Exception):
    """The output path is inside a repository. Fixed sentence: never the path's own text."""


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """[first day, first day of the next month) for `YYYY-MM`."""
    match = _MONTH.match(month)
    if match is None:
        raise ValueError("The month must look like 2026-12.")
    year, number = int(match.group(1)), int(match.group(2))
    start = datetime(year, number, 1)
    end = datetime(year + (number == 12), number % 12 + 1, 1)
    return start, end


# ---- the output path -------------------------------------------------------------------


def refuse_path_inside_a_repo(out: Path) -> Path:
    """The resolved output path, or `RefusedPathError` when it is inside a git repository.

    Resolved first (symlinks followed, `..` removed), so a link out of a repo into it does not
    slip through. Inside means: some folder above it holds `.git`, whichever repository it is
    (this one included: git cannot commit a folder that has no `.git`)."""
    target = out.expanduser().resolve()
    for parent in target.parents:
        if (parent / ".git").exists():
            raise RefusedPathError(REFUSED_INSIDE_REPO)
    return target


def _write_private(path: Path, text: str) -> None:
    """Write `text` to a new private file next to `path`, then swap it into place.

    The temporary file is 0600 from the moment it exists (`mkstemp`), so the text is never in
    a file another user can read, and the swap (`os.replace`) puts a new file where the old
    one was: an old file at 0644, or a second name (hard link) for some other file, is
    replaced and never written through."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".feedback-review-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


# ---- the review ------------------------------------------------------------------------


def sample_up(items: Sequence[FeedbackItem], limit: int = MAX_UP_SAMPLE) -> list[FeedbackItem]:
    """At most `limit` thumbs up, evenly spaced through the month (oldest first), so the same
    ledger always gives the same sample."""
    if len(items) <= limit:
        return list(items)
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


def _fence(text: str) -> tuple[str, str]:
    """A code fence longer than any backtick run in `text`, so the text cannot close it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    mark = "`" * max(3, longest + 1)
    return mark, mark


def _block(text: str) -> str:
    opener, closer = _fence(text)
    return f"{opener}text\n{text}\n{closer}"


def render_review(month: str, items: Sequence[FeedbackItem]) -> str:
    downs = [i for i in items if i.rating is Rating.DOWN]
    ups = [i for i in items if i.rating is Rating.UP]
    shown_ups = sample_up(ups)
    lines = [
        f"# Ask FinHive feedback review, {month}",
        "",
        "Local file. It holds client text: keep it out of git, mail and chat.",
        "",
        f"- {THUMBS_DOWN} {len(downs)}, all shown below",
        f"- {THUMBS_UP} {len(ups)}, {len(shown_ups)} shown "
        f"(an even sample, at most {MAX_UP_SAMPLE})",
        "",
        "To draft eval cases, change `- [ ]` to `- [x]` on the items worth one, then run",
        "`python -m loan_manager.tools.feedback_review --draft-cases <this file> "
        "--out <cases file>`.",
        "",
    ]
    for label, group in ((THUMBS_DOWN, downs), (THUMBS_UP, shown_ups)):
        lines += [f"## {label} answers", ""]
        if not group:
            lines += ["None this month.", ""]
        for number, item in enumerate(group, start=1):
            lines += _render_item(label, number, item)
    return "\n".join(lines).rstrip() + "\n"


def _render_item(label: str, number: int, item: FeedbackItem) -> list[str]:
    lines = [
        f"### {label} {number}. turn {item.turn_id}",
        "",
        f"- asked: {item.created_at.isoformat(timespec='minutes')} (UTC)",
        f"- model: {item.model or 'unknown'}",
        f"- prompt version: {item.prompt_version}",
        f"- outcome: {item.outcome}",
        "",
        "Question:",
        _block(item.question),
        "",
        "Answer:",
        _block(item.answer or "(no answer text)"),
        "",
    ]
    if item.note:
        lines += ["What was missing:", _block(item.note), ""]
    lines += [f"- [ ] draft:{item.turn_id}", ""]
    return lines


def marked_turn_ids(review_text: str) -> list[str]:
    """Turn ids whose mark line is ticked. Lines inside a code fence are skipped, and the
    client's own text always sits inside one, so it cannot tick anything."""
    ids: list[str] = []
    fence: str | None = None
    for raw in review_text.splitlines():
        line = raw.rstrip()
        if fence is not None:
            if re.fullmatch(f"`{{{len(fence)},}}", line):
                fence = None
            continue
        opener = re.match(r"^(`{3,})", line)
        if opener:
            fence = opener.group(1)
            continue
        match = MARK.match(line)
        if match and match.group("box") in "xX" and match.group("turn") not in ids:
            ids.append(match.group("turn"))
    return ids


# ---- candidate eval cases --------------------------------------------------------------


def candidate_case(number: int, month: str, item: FeedbackItem) -> dict[str, object]:
    """An eval row in the shape of `tests/evals/schema.py`, with every key a person must
    author left as null. Nothing is guessed: the expected trace and entity come from the owner."""
    return {
        "id": f"feedback-{month.replace('-', '')}-{number:03d}",
        "suite": "feedback",
        "question": item.question,
        "frozen_today": item.created_at.date().isoformat(),
        "expected_trace": None,
        "expected_entity": None,
        "focus": None,
        "must_not_call": None,
        "_rating": item.rating.value,
        "_what_was_missing": item.note,
    }


def render_cases(month: str, items: Sequence[FeedbackItem]) -> str:
    lines = [
        f"# Candidate eval cases from the {month} feedback review",
        "",
        "Local file, for the owner's approval. It holds client text. Nothing here is in",
        "`tests/evals/`, and nothing is added there automatically.",
        "",
        "For each case you keep: replace every `null` with what the answer SHOULD have done,",
        "swap real names and amounts for the demo fixture's, delete the keys that start with",
        "`_`, and add the row to a cases file by hand.",
        "",
    ]
    if not items:
        lines += ["No item was marked.", ""]
    for number, item in enumerate(items, start=1):
        row = json.dumps(candidate_case(number, month, item), ensure_ascii=False, indent=2)
        lines += [f"## Case {number} (turn {item.turn_id})", "", _block_json(row), ""]
    return "\n".join(lines).rstrip() + "\n"


def _block_json(text: str) -> str:
    opener, closer = _fence(text)
    return f"{opener}json\n{text}\n{closer}"


# ---- the command -----------------------------------------------------------------------


def _default_store() -> TurnFeedbackStore:
    """The real ledger, opened read-only in effect: only `rated_between` and `rated_by_ids`
    are called."""
    from loan_manager.container import Container
    from loan_manager.infrastructure.database.session import DatabaseSession

    DatabaseSession.initialize()
    container = Container()
    container.get_key_ring()
    return container.turn_feedback_store()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m loan_manager.tools.feedback_review",
        description="Write the month's Ask FinHive feedback to a local file outside the repo.",
    )
    parser.add_argument("--month", help="YYYY-MM: write the review of that month")
    parser.add_argument(
        "--draft-cases",
        metavar="REVIEW_FILE",
        help="read the ticked marks of a review file and write candidate eval cases",
    )
    parser.add_argument("--out", required=True, help="the file to write (outside any git repo)")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    store_factory: Callable[[], TurnFeedbackStore] = _default_store,
    out_stream=None,
) -> int:
    say = out_stream or sys.stdout
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:  # argparse exits 2 on bad arguments
        return int(stop.code or 0)
    if bool(args.month) == bool(args.draft_cases):
        print("Give exactly one of --month or --draft-cases.", file=say)
        return 2
    try:
        target = refuse_path_inside_a_repo(Path(args.out))
    except RefusedPathError as refused:
        print(str(refused), file=say)
        return 2
    if args.draft_cases:
        return _draft_cases(Path(args.draft_cases), target, store_factory, say)
    try:
        start, end = month_bounds(args.month)
    except ValueError as bad:
        print(str(bad), file=say)  # the fixed month sentence
        return 2
    try:
        text = render_review(args.month, store_factory().rated_between(start, end))
    except Exception as exc:  # noqa: BLE001 - the type only: str(exc) can carry client text
        print(f"{NOT_READABLE} ({type(exc).__name__})", file=say)
        return 1
    if not _write(target, text, say):
        return 1
    print(f"Wrote {target.name}", file=say)
    return 0


def _draft_cases(
    review: Path,
    target: Path,
    store_factory: Callable[[], TurnFeedbackStore],
    say,
) -> int:
    try:
        text = review.expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        print("The review file could not be read.", file=say)
        return 2
    if review.expanduser().resolve() == target:
        print("The cases file must not be the review file.", file=say)
        return 2
    ids = marked_turn_ids(text)
    month = _month_of(text)
    if month is None:
        print("That does not look like a review file written by --month.", file=say)
        return 2
    try:
        month_bounds(month)  # a month that is not real is refused, as before
        # Only the ticked turns, and only their question and note (S3): the month is not read.
        by_id = {i.turn_id: i for i in store_factory().rated_by_ids(ids)} if ids else {}
        picked = [by_id[t] for t in ids if t in by_id]
        text = render_cases(month, picked)
    except Exception as exc:  # noqa: BLE001 - the type only
        print(f"{NOT_READABLE} ({type(exc).__name__})", file=say)
        return 1
    if not _write(target, text, say):
        return 1
    print(f"Wrote {target.name}", file=say)
    return 0


def _write(target: Path, text: str, say) -> bool:
    """Write the file. On failure say so (the error type only: its text can hold a path)."""
    try:
        _write_private(target, text)
    except Exception as exc:  # noqa: BLE001 - the type only
        print(f"{NOT_WRITTEN} ({type(exc).__name__})", file=say)
        return False
    return True


def _month_of(review_text: str) -> str | None:
    match = re.match(r"# Ask FinHive feedback review, (\d{4}-\d{2})\n", review_text)
    return match.group(1) if match else None


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
