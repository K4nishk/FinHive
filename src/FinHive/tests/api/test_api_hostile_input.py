"""Hostile files and requests (lane h2): each answer is quick, small and never a 500.

With `FINHIVE_TEST_POSTGRES_URL` the NUL test runs on Postgres, the database it is about.
"""

from __future__ import annotations

import io
import time

import pytest
from finhive_app import config
from finhive_app.application.interfaces.identity import Role
from openpyxl import Workbook

from tests import postgres_support as pg
from tests.api.test_api_people import stack as people_stack  # noqa: F401


@pytest.fixture
def stack(request, monkeypatch):
    server = pg.server_url_for_tests()
    if server is None:
        yield request.getfixturevalue("people_stack")
        return
    with pg.throwaway_database(server) as url:
        monkeypatch.setenv(config.DATABASE_URL_ENV, url.render_as_string(hide_password=False))
        yield request.getfixturevalue("people_stack")


def upload(stack, path: str, name: str, data: bytes):
    return stack.client.post(path, files={"file": (name, data)}, headers=stack.auth())


@pytest.mark.parametrize("target, letter", [("securities", ""), ("deposits", "D")])
def test_a_reference_id_of_thousands_of_digits_is_a_bad_row(stack, target, letter):
    text = f"borrower_name,amount,reference_id\nx,1,{letter}2026_05_{'9' * 5000}\n"
    made = upload(stack, f"/api/imports?target={target}", "a.csv", text.encode())
    assert made.status_code == 201, made.text
    assert made.json()["preview"]["problems"] == [
        {"code": "value_out_of_range", "line": 2, "field": "reference_id"}
    ]


@pytest.mark.parametrize("cell", ["1" + " " * 60_000 + "x", "9" * 130_000])
def test_a_long_amount_cell_does_not_hold_the_server(stack, cell):
    body = "borrower_name,amount\n" + f"x,{cell}\n" * 10
    started = time.perf_counter()
    made = upload(stack, "/api/imports", "a.csv", body.encode())
    assert time.perf_counter() - started < 3  # was over a minute
    assert made.json()["preview"]["total_invalid"] == 10


@pytest.mark.parametrize(
    "path, header",
    [
        ("/api/imports", ["borrower_name", "amount"]),
        ("/api/imports?target=deposits", ["borrower_name", "amount"]),
        ("/api/people/pan-imports", ["Party", "PAN"]),
    ],
)
def test_one_long_text_in_every_cell_of_a_small_workbook_is_refused(stack, path, header):
    """The workbook keeps the text once; the rows would copy it once for each cell."""
    book = Workbook()
    book.active.append(header)
    for _ in range(2000):
        book.active.append(["a" * 32_000, "1"])
    data = io.BytesIO()
    book.save(data)
    assert len(data.getvalue()) < 100_000
    refused = upload(stack, path, "a.xlsx", data.getvalue())
    assert refused.status_code == 422
    assert refused.json()["errors"][0]["code"] == "file_too_large"


@pytest.mark.parametrize("list_name", ["securities", "deposits"])
@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE", "POST"])
def test_a_nul_in_a_reference_id_is_not_found(stack, list_name, method):
    url = f"/api/{list_name}/a%00b" + ("/paid-off" if method == "POST" else "")
    body = {
        "PATCH": {"amount": 5},
        "POST": {"paidoff_date": "2026-05-01", "interest_rate": "1"},
    }.get(method)
    headers = {**stack.auth(), "If-Match": '"v1"'}
    assert stack.client.request(method, url, json=body, headers=headers).status_code == 404


@pytest.mark.parametrize("as_of", ["0001-01-01", "1899-12-31", "2201-01-01", "9999-12-31"])
def test_a_summary_far_from_today_is_a_422(stack, as_of):
    for period in ("month", "quarter", "year"):
        answer = stack.client.get(
            "/api/portfolio/summary",
            params={"as_of": as_of, "period": period},
            headers=stack.auth(Role.VIEWER),
        )
        assert answer.status_code == 422
