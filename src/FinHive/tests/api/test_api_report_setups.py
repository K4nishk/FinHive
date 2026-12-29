"""Saved report setups (Q239), through the real Container. Made-up names only."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from finhive_app import config
from finhive_app.application.interfaces.identity import Role
from finhive_app.application.use_cases.reports import report_setups
from finhive_app.infrastructure.database.session import DatabaseSession
from sqlalchemy import text

from tests.api.test_api_people import stack  # noqa: F401 - the fixture

URL = "/api/report-setups"
QUARTERLY = {
    "list_name": "deposits", "name": "Quarterly, 12%", "mode": "Daily", "interest_rate": "12",
    "commission_rate": "0.15", "commission_per": "month", "period": 90, "unit": "days", "tds": True,
}


def save(s, role=Role.OWNER, **change):
    return s.client.post(URL, json={**QUARTERLY, **change}, headers=s.auth(role))


def names(s, role=Role.OWNER) -> list[str]:
    answer = s.client.get(URL, headers=s.auth(role))
    assert answer.status_code == 200, answer.text
    return [item["name"] for item in answer.json()["items"]]


def test_a_setup_comes_back_as_it_was_typed_for_everybody_on_the_ledger(stack):  # noqa: F811
    made = save(stack, Role.BOOKKEEPER)
    assert made.status_code == 201, made.text
    for role in Role:
        items = stack.client.get(URL, headers=stack.auth(role)).json()["items"]
        assert items == [{**QUARTERLY, "setup_id": made.json()["setup_id"]}]


def test_a_viewer_and_a_stranger_save_and_delete_nothing(stack):  # noqa: F811
    made = save(stack).json()
    assert save(stack, Role.VIEWER, name="other").status_code == 403
    gone = stack.client.delete(f"{URL}/{made['setup_id']}", headers=stack.auth(Role.VIEWER))
    assert gone.status_code == 403
    assert stack.client.get(URL).status_code == 401
    assert stack.client.post(URL, json=QUARTERLY).status_code == 401
    assert names(stack) == ["Quarterly, 12%"]


def test_a_name_is_used_once_in_a_list_until_the_person_says_replace(stack):  # noqa: F811
    first = save(stack).json()
    again = save(stack, name="  quarterly,   12% ", interest_rate="13")
    assert (again.status_code, again.json()["code"]) == (409, "setup_exists")
    assert "quarterly" not in again.text.lower()
    other_list = save(
        stack, list_name="securities", mode="Monthly", unit="months", commission_per="year"
    )
    assert other_list.status_code == 201
    replaced = save(stack, name="quarterly, 12%", interest_rate="13", replace=True).json()
    assert (replaced["setup_id"], replaced["interest_rate"]) == (first["setup_id"], "13")
    assert len(names(stack)) == 2


def test_a_setup_can_be_deleted_once(stack):  # noqa: F811
    made = save(stack).json()
    url = f"{URL}/{made['setup_id']}"
    assert stack.client.delete(url, headers=stack.auth(Role.BOOKKEEPER)).status_code == 204
    assert stack.client.delete(url, headers=stack.auth()).status_code == 404
    assert names(stack) == []


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 61},
        {"interest_rate": "100.01"},
        {"interest_rate": "1.234"},
        {"commission_rate": "8.34"},  # above 100% a year
        {"period": 0},
        {"period": 1000},
        {"unit": "months"},  # Daily is days
        {"mode": "Paidoff"},
        {"list_name": "securities"},  # a commission a month is for deposits
        {"extra": 1},
    ],
)
def test_inputs_that_a_report_would_refuse_are_not_saved(stack, change):  # noqa: F811
    answer = save(stack, **change)
    assert answer.status_code == 422, answer.text
    assert names(stack) == []


def test_the_list_of_setups_has_an_end(stack, monkeypatch):  # noqa: F811
    monkeypatch.setattr(report_setups, "MAX_SETUPS", 1)
    assert save(stack).status_code == 201
    full = save(stack, name="one more")
    assert (full.status_code, full.json()["code"]) == (409, "too_many_setups")
    assert save(stack, replace=True).status_code == 201


def test_the_name_is_encrypted_in_the_ledger_and_in_no_log(stack, caplog):  # noqa: F811
    with caplog.at_level(logging.DEBUG):
        assert save(stack, name="zubin testwala 12%").status_code == 201
        assert save(stack, name="zubin testwala 12%").status_code == 409
        assert names(stack) == ["zubin testwala 12%"]
    assert "zubin" not in caplog.text
    with DatabaseSession.get_session() as session:
        cell, version = session.execute(
            text("SELECT name_ct, key_version FROM report_setups")
        ).one()
    assert b"zubin" not in bytes(cell) and version >= 1
    if Path(config.DB_PATH).is_file():
        assert b"zubin" not in Path(config.DB_PATH).read_bytes()
