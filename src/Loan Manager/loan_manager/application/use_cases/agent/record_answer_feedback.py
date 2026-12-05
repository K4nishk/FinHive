"""RecordAnswerFeedback: a thumbs up or down on one Ask FinHive answer (Q40, KCH-191, AF4).

`RecordAnswerFeedback(store).execute(turn_id, rating, note, principal)` rates a turn the
caller asked. Rating again changes it: the latest call wins, and a rating of `up` carries no
note (a reason left from an earlier thumbs down would otherwise outlive the opinion it
explained). Any role may rate its own turns; there is no role check because there is no
other person's turn it could reach.

NPI: the note is free text. It is trimmed, bounded at `MAX_NOTE_CHARS`, stored encrypted by
the store, and never put on a log line, a metric or an error: both errors below are fixed
sentences.
"""

from __future__ import annotations

from loan_manager.application.interfaces.identity import Principal
from loan_manager.application.interfaces.turn_feedback import (
    MAX_NOTE_CHARS,
    Rating,
    TurnFeedbackStore,
)


class TurnNotFoundError(Exception):
    """No turn of this caller's has that id. Also what another person's turn looks like."""

    def __init__(self) -> None:
        super().__init__("There is no such answer to rate.")


class InvalidFeedbackError(ValueError):
    """The note is too long, or came with a thumbs up. A fixed sentence: never the note."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)


class RecordAnswerFeedback:
    def __init__(self, store: TurnFeedbackStore) -> None:
        self._store = store

    def execute(
        self, turn_id: str, rating: Rating | str, note: str | None, principal: Principal
    ) -> None:
        try:
            rating = Rating(rating)
        except ValueError:
            raise InvalidFeedbackError("The rating must be up or down.") from None
        text = _clean_note(note)
        if text is not None and rating is Rating.UP:
            raise InvalidFeedbackError("Only a thumbs down takes a note.")
        if not self._store.rate(turn_id, principal.user_id, rating, text):
            raise TurnNotFoundError()


def _clean_note(note: str | None) -> str | None:
    if note is None:
        return None
    text = note.strip()
    if len(text) > MAX_NOTE_CHARS:
        raise InvalidFeedbackError(f"The note is longer than {MAX_NOTE_CHARS} characters.")
    return text or None
