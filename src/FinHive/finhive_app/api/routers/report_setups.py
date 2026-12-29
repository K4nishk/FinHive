"""Saved report setups (Q239): mode, rates, period, unit and TDS under a name.

Everybody signed in reads them; a bookkeeper or the owner saves and deletes them. All members share
one list. The name travels in the body, never in a URL (Q36), and is encrypted in the ledger.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Response
from pydantic import Field, StrictBool, model_validator

from finhive_app.api.deps import BookkeeperDep, ContainerDep, PrincipalDep
from finhive_app.api.errors import problem_response
from finhive_app.api.models.calculations import FormMode, Period, Rate, Strict
from finhive_app.api.models.common import FieldProblem, Problem
from finhive_app.application.use_cases.reports.report_setups import (
    ListReportSetups,
    RemoveReportSetup,
    SaveReportSetup,
    SetupRefused,
)
from finhive_app.domain.entities.report_setup import ReportSetup, SetupInputs
from finhive_app.domain.value_objects.status import ExtensionPeriodUnit, ReportList

router = APIRouter(prefix="/api/report-setups", tags=["reports"])

SetupId = Annotated[int, Path(ge=1, le=2_147_483_647)]
_UNIT_OF = {"Monthly": ExtensionPeriodUnit.MONTHS, "Daily": ExtensionPeriodUnit.DAYS}
_AUTH: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "A viewer may not do this"},
}


class SetupBody(Strict):
    list_name: ReportList
    name: str = Field(min_length=1, max_length=60)
    mode: FormMode
    interest_rate: Rate
    commission_rate: Rate = Field(description="As typed: a month or a year, by `commission_per`")
    commission_per: Literal["month", "year"] = "year"
    period: Period
    unit: ExtensionPeriodUnit
    tds: StrictBool = False

    @model_validator(mode="after")
    def _agree(self) -> SetupBody:
        if _UNIT_OF.get(self.mode, self.unit) != self.unit:
            raise ValueError("the unit does not fit the mode")
        if self.commission_per == "month":
            if self.list_name != ReportList.DEPOSITS:
                raise ValueError("a commission a month is for deposits")
            if self.commission_rate * 12 > 100:
                raise ValueError("the commission is above 100% a year")
        return self


class SetupSaveRequest(SetupBody):
    replace: StrictBool = Field(default=False, description="Write over the setup with this name")


class SetupResponse(SetupBody):
    setup_id: int

    @classmethod
    def of(cls, setup: ReportSetup) -> SetupResponse:
        i = setup.inputs
        return cls(
            setup_id=setup.id,
            list_name=setup.list_name,
            name=setup.name,
            mode=i.mode,  # type: ignore[arg-type]
            interest_rate=Decimal(i.interest_rate),
            commission_rate=Decimal(i.commission_rate),
            commission_per=i.commission_per,  # type: ignore[arg-type]
            period=i.period,
            unit=ExtensionPeriodUnit(i.unit),
            tds=i.tds,
        )


class SetupsResponse(Strict):
    items: list[SetupResponse]


def _refused(exc: SetupRefused) -> Response:
    if exc.code == "not_found":
        return problem_response(404, "not_found", "Not found")
    if exc.code == "name_required":
        return problem_response(
            422,
            "validation_failed",
            "The request is not valid",
            errors=[FieldProblem(loc=["body", "name"], code=exc.code)],
        )
    title = {
        "setup_exists": "A setup with this name is already saved",
        "too_many_setups": "The list of setups is full",
    }[exc.code]
    return problem_response(409, exc.code, title)


@router.get("", response_model=SetupsResponse, responses={401: _AUTH[401]})
def list_setups(principal: PrincipalDep, container: ContainerDep) -> SetupsResponse:
    """The setups of both lists, by name."""
    setups = ListReportSetups(container.get_uow).execute()
    return SetupsResponse(items=[SetupResponse.of(s) for s in setups])


@router.post(
    "",
    status_code=201,
    response_model=SetupResponse,
    responses={
        **_AUTH,
        409: {"model": Problem, "description": "`setup_exists` or `too_many_setups`"},
    },
)
def save_setup(body: SetupSaveRequest, principal: BookkeeperDep, container: ContainerDep):
    """Save the inputs under a name. `replace` writes over the setup that has the name."""
    inputs = SetupInputs(
        mode=body.mode,
        interest_rate=str(body.interest_rate),
        commission_rate=str(body.commission_rate),
        commission_per=body.commission_per,
        period=body.period,
        unit=body.unit.value,
        tds=body.tds,
    )
    try:
        saved = SaveReportSetup(container.get_uow).execute(
            body.list_name, body.name, inputs, replace=body.replace
        )
    except SetupRefused as exc:
        return _refused(exc)
    return SetupResponse.of(saved)


@router.delete(
    "/{setup_id}",
    status_code=204,
    response_class=Response,
    responses={**_AUTH, 404: {"model": Problem, "description": "No such setup"}},
)
def remove_setup(setup_id: SetupId, principal: BookkeeperDep, container: ContainerDep) -> Response:
    """Delete a setup. The reports made with it do not change."""
    try:
        RemoveReportSetup(container.get_uow).execute(setup_id)
    except SetupRefused as exc:
        return _refused(exc)
    return Response(status_code=204)
