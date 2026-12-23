"""The DEPOSITS review's findings (wave 5): the code that still read `securities` only, and the
bounds an extension could pass. Made-up data only.
"""

from __future__ import annotations

from datetime import date

import pytest
from finhive_app.application.dtos.security_dto import ExtendSecurityDTO
from finhive_app.application.interfaces.spreadsheet import SpreadsheetSource
from finhive_app.application.security_errors import DateOutOfRange
from finhive_app.application.use_cases.data.import_securities import ImportSecurities
from finhive_app.application.use_cases.securities.extend_security import ExtendSecurity
from finhive_app.infrastructure.database.models import DepositMetaModel
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.seed import demo_seed
from sqlalchemy.orm import sessionmaker

from tests.api.test_api_deposits import add, rows, stack, v  # noqa: F401 - `stack` is a fixture
from tests.api.test_api_import_deposits import codes, row, sheet, upload


def test_ask_finhive_hides_a_name_that_only_a_deposit_holds(stack):  # noqa: F811
    """M1: every name in the ledger is a code before a question goes to the model (D3)."""
    add(stack, "deposits", depositor_name="delta services")
    conversation = stack.container.get_start_agent_conversation().execute()
    sent = conversation.token_map.tokenise_prompt("total for delta services")
    assert "delta" not in str(sent).lower() and "services" not in str(sent).lower()


@pytest.mark.parametrize("deposit_side", ["deposits", "deposit_meta"])
def test_a_ledger_that_holds_only_deposits_is_not_empty_to_the_seeder(stack, deposit_side):  # noqa: F811
    """S1: the demo seeder must never write into a ledger that holds real deposits."""
    factory = sessionmaker(bind=DatabaseSession.get_engine())
    assert demo_seed._server_ledger_is_empty(factory) is True
    if deposit_side == "deposits":
        add(stack, "deposits")
    else:  # every deposit deleted: the counter still says the ledger was used
        with factory() as session:
            session.add(DepositMetaModel(year_month="2026_05", last_order=3))
            session.commit()
    assert demo_seed._server_ledger_is_empty(factory) is False


def test_extending_a_deposit_past_2200_is_refused_and_writes_nothing(stack):  # noqa: F811
    add(stack, "deposits", giving_date="2199-01-01", due_date="2200-10-01")
    before = rows(stack, "deposits")
    got = stack.client.post(
        "/api/deposits/extend",
        json={"reference_ids": ["D2026_05_1"], "extension_period": 3, "interest_rate": "1"},
        headers=stack.auth(),
    )
    assert got.status_code == 422 and got.json()["errors"][0]["code"] == "date_out_of_range"
    assert rows(stack, "deposits") == before


def test_extending_one_security_past_2200_is_refused_by_the_api_rules(stack):  # noqa: F811
    ref = add(stack, "securities", giving_date="2199-01-01", due_date="2200-10-01")["reference_id"]
    extend = ExtendSecurity(
        stack.container.get_uow, stack.container.event_bus, stack.container.clock
    )
    with pytest.raises(DateOutOfRange):
        extend.execute(ref, ExtendSecurityDTO(extension_period=92), 1, strict=True)
    assert rows(stack, "securities")[0]["due_date"] == "2200-10-01"
    # the last day itself is allowed
    assert extend.execute(
        ref, ExtendSecurityDTO(extension_period=2), 1, strict=True
    ).due_date == date(2200, 12, 1)


@pytest.mark.parametrize("list_name", ["securities", "deposits"])
def test_a_due_period_alone_cannot_put_the_due_date_past_2200(stack, list_name):  # noqa: F811
    made = add(stack, list_name, giving_date="2190-01-01", due_date="2190-06-01")
    before = rows(stack, list_name)
    got = stack.client.patch(
        f"/api/{list_name}/{made['reference_id']}",
        json={"due_period": 200},
        headers={**stack.auth(), **v(1)},
    )
    assert got.status_code == 422 and got.json()["errors"][0]["code"] == "date_out_of_range"
    assert rows(stack, list_name) == before


@pytest.mark.parametrize(
    "target, wrong_id",
    [
        ("securities", "d2026_05_1"),
        ("securities", "D2026-05-1"),
        ("deposits", "2026-05-001"),
    ],
)
def test_another_spelling_of_the_other_lists_id_is_refused_too(stack, target, wrong_id):  # noqa: F811
    """N1: not a "legacy id" that quietly becomes a new row of this list."""
    preview = upload(stack, sheet(row(wrong_id)), target).json()["preview"]
    assert preview["total_new"] == 0
    assert codes(preview) == ["reference_id_other_list"]


def test_the_importer_refuses_the_other_lists_id_without_being_asked(stack):  # noqa: F811
    """S3: a deposits export read with no rules at all must not become new securities."""
    source = SpreadsheetSource("import.csv", sheet(row("D2026_05_1")))
    preview = ImportSecurities(
        stack.container.get_uow, stack.container.get_spreadsheet_reader(), stack.container.clock
    ).preview(source)
    assert (preview.total_new, preview.total_invalid) == (0, 1)
