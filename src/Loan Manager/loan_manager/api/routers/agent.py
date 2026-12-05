"""`/api/agent`: AF4, the thumbs under an Ask FinHive answer (wave 3, lane W-F; Q40, KCH-191).

`POST /api/agent/turns/{turn_id}/feedback` rates one turn and answers 204. Every signed-in
role may rate, because a person can rate only the turns they asked: another person's turn is
404, the same answer as a turn that does not exist, so a turn id cannot be probed. Rating
again changes the rating. The note is NPI: it is stored encrypted and never reaches a log
line, a metric or an error body.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Response

from loan_manager.api.deps import ContainerDep, PrincipalDep
from loan_manager.api.errors import problem_response
from loan_manager.api.models.agent import FeedbackRequest
from loan_manager.api.models.common import Problem
from loan_manager.application.use_cases.agent.record_answer_feedback import (
    InvalidFeedbackError,
    TurnNotFoundError,
)

router = APIRouter(prefix="/api/agent", tags=["agent"])

# A turn id is a UUID (hex or dashed). Anything else cannot be one of ours.
TurnIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,36}$", max_length=36)]

_FEEDBACK_ERRORS: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Not signed in"},
    404: {"model": Problem, "description": "None of your answers has that id"},
}


@router.post(
    "/turns/{turn_id}/feedback",
    status_code=204,
    response_class=Response,
    responses=_FEEDBACK_ERRORS,
)
def rate_turn(
    turn_id: TurnIdPath, body: FeedbackRequest, container: ContainerDep, principal: PrincipalDep
) -> Response:
    try:
        container.get_record_answer_feedback().execute(turn_id, body.rating, body.note, principal)
    except TurnNotFoundError:
        raise HTTPException(status_code=404) from None
    except InvalidFeedbackError:
        return problem_response(422, "validation_failed", "The request is not valid")
    return Response(status_code=204)
