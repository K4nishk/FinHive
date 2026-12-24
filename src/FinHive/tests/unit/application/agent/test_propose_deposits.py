"""Q220: Ask proposes on the Deposits list, and asks which list when both could be meant."""
from __future__ import annotations

from datetime import date

import pytest
from finhive_app.application.agent.tool_registry import parse_args
from finhive_app.application.agent.tools.propose_common import list_asked_for
from finhive_app.application.agent.tools.propose_tools import build_propose_registry
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.domain.value_objects.reference_id import DEPOSIT_REFERENCE_PREFIX
from finhive_app.domain.value_objects.status import ReportList, SecurityStatus

from .conftest import make_security, uow_factory_for


def _entry(amount: int, prefix: str = ""):
    return make_security(
        reference_prefix=prefix,
        amount=amount,
        borrower_group="sharma group",
        status=SecurityStatus.ACTIVE,
        giving_date=date(2026, 1, 1),
        due_date=date(2026, 3, 1),
    )


def _rig(securities, deposits, user_request="extend"):
    reports: list = []
    base = uow_factory_for(securities, reports)
    other = uow_factory_for(deposits)

    def factory():
        uow = base()
        uow.deposits = other().securities
        return uow

    registry = build_propose_registry(
        factory, FixedClock(date(2026, 6, 1)), EventBus(), user_request=user_request
    )
    return lambda name, args: registry.handler(name)(parse_args(name, args)), reports


def test_a_deposit_is_extended_as_a_deposits_report() -> None:
    deposit = _entry(1001, DEPOSIT_REFERENCE_PREFIX)
    call, reports = _rig([], [deposit])
    result = call(
        "extend_security", {"ref_id": str(deposit.reference_id), "months": 1, "rate": 10}
    )
    assert result["ok"] and result["list"] == "deposit_list"
    assert reports[0].list_name is ReportList.DEPOSITS
    assert str(reports[0].records[0].interest_amount) == "8.00"
    assert reports[0].records[0].post_extension_due_date == date(2026, 4, 1)


def test_a_reference_in_both_lists_asks_which_before_proposing() -> None:
    entry = _entry(1000)
    call, reports = _rig([entry], [entry])
    args = {"ref_id": str(entry.reference_id), "months": 1, "rate": 10}
    assert call("extend_security", args)["error"]["code"] == "CONFIRM_REQUIRED"
    batch = {"borrower_group": "sharma group", "months": 1, "rate": 10}
    assert call("extend_overdue_batch", batch)["error"]["code"] == "CONFIRM_REQUIRED"
    assert reports == []
    # the model's own pick is not the user's word
    picked = call("extend_overdue_batch", {**batch, "list": "security_list"})
    assert picked["error"]["code"] == "CONFIRM_REQUIRED" and reports == []
    call, reports = _rig([entry], [entry], user_request="extend the overdue deposits")
    done = call("extend_overdue_batch", {**batch, "list": "security_list"})
    assert done["ok"], done
    assert reports[0].list_name is ReportList.DEPOSITS
    assert reports[0].records[0].post_extension_due_date == date(2026, 4, 1)


@pytest.mark.parametrize(
    ("words", "chosen", "expected"),
    [
        ("a new deposit", None, ReportList.DEPOSITS),
        ("a new loan, depositor Ravi", None, ReportList.SECURITIES),
        ("a new deposit", "security_list", ReportList.DEPOSITS),
        ("add this one", "security_list", None),
        ("a deposit like the security", "deposit_list", ReportList.DEPOSITS),
        ("a deposit like the security", None, None),
    ],
)
def test_the_users_own_words_name_the_list(words, chosen, expected) -> None:
    assert list_asked_for(chosen, words) is expected
