"""A made-up PC ledger for the tests of `tools.move_ledger`: every table that moves has rows, and so
has each table that stays. The names, PANs, amounts and keys are invented."""

from __future__ import annotations

import base64
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from finhive_app import config
from finhive_app.infrastructure.alembic_migrations import upgrade_to_head
from finhive_app.infrastructure.auth.models import MembershipModel, RefreshTokenModel
from finhive_app.infrastructure.database.models import (
    AgentDecisionTallyModel,
    AgentTurnModel,
    Base,
    DepositMetaModel,
    DepositModel,
    MetricsDailyModel,
    MetricsEventModel,
    PanEventModel,
    PersonPanModel,
    ReportMetaModel,
    ReportModel,
    ReportRecordModel,
    ReportSetupModel,
    SecurityHistoryModel,
    SecurityMetaModel,
    SecurityModel,
    UserPreferencesModel,
)
from finhive_app.infrastructure.database.session import create_sqlite_engine
from finhive_app.infrastructure.security.key_provider import (
    replace_key_file,
    set_active_key_ring,
)
from sqlalchemy.orm import Session

from finhive.db.keys import KeyRing

PC_MASTER, SERVER_MASTER = b"\x61" * 32, b"\x62" * 32
PC_RING = KeyRing(current_version=1, masters={1: PC_MASTER})
SERVER_RING = KeyRing(current_version=3, masters={3: SERVER_MASTER})
B64_PC = base64.b64encode(PC_MASTER).decode()
B64_SERVER = base64.b64encode(SERVER_MASTER).decode()
SERVER_KEYS = {"FINHIVE_KEY_VERSION": "3", "FINHIVE_MASTER_KEY_V3": B64_SERVER}

PC_OWNER = "0a000000-0000-4000-8000-000000000001"
PC_CLERK = "0a000000-0000-4000-8000-000000000002"  # has left: no account and no role
SERVER_OWNER = "0b000000-0000-4000-8000-000000000001"
SERVER_CLERK = "0b000000-0000-4000-8000-000000000002"
PEOPLE = {PC_OWNER: SERVER_OWNER, PC_CLERK: SERVER_CLERK}
MAP = [f"--map-user={pc}={server}" for pc, server in PEOPLE.items()]

BORROWER, GROUP, DEPOSITOR = "quorra zandt", "zandt family", "mirelle okonk"
PAN, EMAIL, REQUEST = "ABCPZ1234K", "owner@invented.example", "extend quorra by two months"
AMOUNT = 7318250
SECRETS = (
    BORROWER, "quorra", GROUP, DEPOSITOR, "mirelle", PAN, EMAIL, str(AMOUNT), B64_PC, B64_SERVER,
)  # fmt: skip
WHEN = datetime(2026, 12, 1, 9, 30, 15, 123456)
REMOVED_PERSON = 9  # the highest person number ever given out; that person is gone


def ledger_row(reference_id: str, **changes) -> dict:
    return {
        "reference_id": reference_id,
        "borrower_name": BORROWER,
        "borrower_group": GROUP,
        "depositor_name": DEPOSITOR,
        "depositor_group": None,
        "amount": AMOUNT,
        "giving_date": date(2026, 6, 1),
        "due_period": 12,
        "due_date": date(2099, 6, 1),
        "status": "Active",
        "is_active": True,
        "created_at": WHEN,
        "updated_at": WHEN,
        **changes,
    }


def make_pc_ledger(path: Path | None = None) -> Path:
    """Write the ledger under the PC's key where FinHive looks for it, with the key file and the
    accounts file beside it."""
    path = config.DB_PATH if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_key_file(
        config.KEY_FILE, {"FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": B64_PC}
    )
    auth = config.DATA_DIR / "auth"
    auth.mkdir(parents=True, exist_ok=True)
    account = {"user_id": PC_OWNER, "email": EMAIL, "password_hash": "invented"}
    (auth / "accounts.json").write_text(json.dumps({"accounts": [account]}), encoding="utf-8")
    engine = create_sqlite_engine(path)
    Base.metadata.create_all(engine)
    upgrade_to_head(engine)
    set_active_key_ring(PC_RING)
    with Session(engine) as s:
        _add_rows(s)
        s.commit()
    with Session(engine) as s:  # one row was changed, so its version number is not 1
        s.get(SecurityModel, 4).due_period = 24
        s.delete(s.get(PersonPanModel, REMOVED_PERSON))
        s.commit()
    engine.dispose()
    return path


def _add_rows(s: Session) -> None:
    s.add(SecurityModel(id=4, **ledger_row("2026_06_001", depositor_group="okonk group")))
    s.add(SecurityModel(id=7, **ledger_row("2026_06_002", borrower_name="  Quorra ZANDT ")))
    s.add(DepositModel(id=3, **ledger_row("D2026_06_1", amount=0, depositor_group=GROUP)))
    closed = ledger_row("2026_05_001", depositor_group=GROUP)
    for name in ("due_period", "status", "is_active", "created_at", "updated_at"):
        del closed[name]
    s.add(SecurityHistoryModel(**closed, paidoff_date=date(2026, 11, 2), archived_at=WHEN))
    s.add(SecurityMetaModel(year_month="2026-06", last_order=2))
    s.add(DepositMetaModel(year_month="2026-06", last_order=1))
    s.add(ReportMetaModel(report_date="20261201", last_order=2))
    common = {"created_at": WHEN, "updated_at": WHEN, "expires_at": datetime(2099, 1, 1)}
    s.add(
        ReportModel(
            report_id="RPT_20261201_001", report_mode="Monthly", status="Approved", actor="AGENT",
            user_request=REQUEST, turn_id="turn-1", owner_edited=True, modified_by=PC_CLERK,
            modified_at=WHEN, decided_by=PC_OWNER, decided_at=WHEN, **common,
        )
    )  # fmt: skip
    s.add(
        ReportModel(
            report_id="RPT_20261201_002", report_mode="Monthly", status="Pending",
            list_name="deposits", **common,
        )
    )  # fmt: skip
    s.flush()
    for number, reference in ((1, "2026_06_001"), (2, "D2026_06_1")):
        s.add(
            ReportRecordModel(
                report_id=f"RPT_20261201_00{number}", reference_id=reference,
                borrower_name=BORROWER, borrower_group=GROUP,
                depositor_name=DEPOSITOR, depositor_group=GROUP, amount=AMOUNT, due_period=12,
                giving_date=date(2026, 6, 1), due_date=date(2099, 6, 1), extension_period=2,
                extension_period_unit="months", interest_rate=Decimal("1.55"),
                commission_rate=Decimal("0.25"), tds_flag=True,
                interest_amount=Decimal("226865.75"), commission_amount=Decimal("36591.25"),
                tds_amount=Decimal("22686.58"), chq_amount=Decimal("240770.42"),
                paidoff_date=date(2026, 11, 2) if reference.startswith("D") else None,
                post_extension_giving_date=date(2099, 6, 1),
                post_extension_due_date=date(2099, 8, 1), original_period=3,
                original_unit="months", original_tds=False,
                original_interest_rate=Decimal("1.50"), original_commission_rate=Decimal("0.25"),
            )
        )  # fmt: skip
    s.add(
        AgentTurnModel(
            id="turn-1", conversation_id="talk-1", user_message=REQUEST,
            react_trace={"events": [{"text": "नमस्ते"}], "asked_by": PC_OWNER},
            prompt_tokens=10, completion_tokens=4, cost_usd="0.000123", model="m1",
            finish_reason="stop", partly_unpriced=False,
            latency_ms=5, key_version=1, created_at=WHEN,
            prompt_version="p1", outcome="answered", step_count=1, eval_scores={"ok": 1},
            feedback="down", feedback_note="quorra is missing", asked_by=PC_OWNER,
        )
    )  # fmt: skip
    s.add(AgentDecisionTallyModel(outcome="approved", reports=5))
    s.add(PersonPanModel(id=2, name=BORROWER, pan=PAN, key_version=1))
    s.add(ReportSetupModel(
        list_name="deposits", name=BORROWER, mode="Daily", interest_rate="12",
        commission_rate="0.15", commission_per="month", period=90, unit="days", tds=True,
        key_version=1,
    ))
    s.add(PersonPanModel(id=REMOVED_PERSON, name=DEPOSITOR, pan="ABCPZ9999K", key_version=1))
    event = {"at": WHEN, "person_id": 2, "user_id": PC_OWNER}
    s.add(PanEventModel(**event, action="added", name=BORROWER, key_version=1))
    s.add(PanEventModel(**event, action="revealed", name=None, key_version=None))  # before 0021
    colours = {"Active": {"background": "#112233", "text": "#ddeeff"}}
    s.add(UserPreferencesModel(user_id=PC_OWNER, theme="dark", status_colours=colours,
                               value_size="large", heading_size="small",
                               updated_at=WHEN))  # fmt: skip
    s.add(UserPreferencesModel(user_id=PC_CLERK, theme=None, status_colours=None,
                               updated_at=WHEN))  # fmt: skip
    # What stays on the PC.
    s.add(MembershipModel(user_id=PC_OWNER, org_id="pc-org", org_name="PC", role="owner",
                          active=True, created_at=WHEN, updated_at=WHEN))  # fmt: skip
    s.add(RefreshTokenModel(token_hash="f" * 64, user_id=PC_OWNER, expires_at=1))
    s.add(MetricsEventModel(at=WHEN, kind="use_case", name="GetDues", duration_ms=1, outcome="ok"))
    s.add(MetricsDailyModel(day=date(2026, 1, 1), kind="use_case", name="GetDues", outcome="ok",
                            calls=1, total_ms=1, max_ms=1))  # fmt: skip
