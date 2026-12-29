"""Moving a made-up PC ledger (SQLite) to an empty server database (Postgres).

Each test gets a database of its own on the server that `FINHIVE_TEST_POSTGRES_URL` names, and
skips when it is unset. Nothing here has run against a real Supabase project.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.api.deps import get_principal
from finhive_app.application.interfaces.identity import Principal, Role
from finhive_app.infrastructure.alembic_migrations import SERVER_UPGRADE_LOCK_KEY, upgrade_to_head
from finhive_app.infrastructure.auth.models import MembershipModel
from finhive_app.infrastructure.database import database_url, row_security
from finhive_app.infrastructure.database.models import (
    AgentTurnModel,
    Base,
    DepositModel,
    PanEventModel,
    PersonPanModel,
    ReportModel,
    ReportRecordModel,
    ReportSetupModel,
    SecurityHistoryModel,
    SecurityModel,
    UserPreferencesModel,
)
from finhive_app.infrastructure.database.schema import ensure_schema
from finhive_app.infrastructure.database.session import DatabaseSession, create_sqlite_engine
from finhive_app.infrastructure.security.key_provider import set_active_key_ring
from finhive_app.tools import move_ledger, move_ledger_tables
from sqlalchemy import LargeBinary, column, event, inspect, select, table, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session

from finhive.db.blind_index import compute_blind_index
from finhive.db.encryption import DecryptionError, decrypt_field
from tests import move_ledger_support as made
from tests import postgres_support as pg

MODELS = {m.class_.__tablename__: m.class_ for m in Base.registry.mappers}


@dataclass
class Move:
    pc: Path
    url: URL
    server: Engine
    env: dict[str, str]


@pytest.fixture
def move() -> Iterator[Move]:
    """The PC ledger, and a server database at the head with two members and no other row."""
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        engine = database_url.create_database_engine(url)
        ensure_schema(engine)
        Base.metadata.create_all(engine)
        upgrade_to_head(engine)
        with engine.begin() as conn:
            row_security.enable_row_level_security(conn)
        with Session(engine) as s:
            for who, role in ((made.SERVER_OWNER, "owner"), (made.SERVER_CLERK, "bookkeeper")):
                s.add(MembershipModel(user_id=who, org_id="server-org", org_name="Server",
                                      role=role, active=role == "owner", created_at=made.WHEN,
                                      updated_at=made.WHEN))  # fmt: skip
            s.commit()
        env = {
            config.DATABASE_URL_ENV: url.render_as_string(hide_password=False),
            **made.SERVER_KEYS,
        }
        try:
            yield Move(made.make_pc_ledger(), url, engine, env)
        finally:
            engine.dispose()


def _run(move: Move, capsys, *flags: str) -> tuple[int, str, str]:
    code = move_ledger.main(list(flags), env=move.env)
    out = capsys.readouterr()
    for secret in (*made.SECRETS, move.url.database, str(move.pc)):
        assert secret not in out.out + out.err
    return code, out.out, out.err


def _move(move: Move, capsys) -> str:
    code, out, err = _run(move, capsys, "--write", *made.MAP)
    assert (code, err) == (0, "")
    return out


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {name: move_ledger_tables.count(conn, name) for name in move_ledger_tables.MOVED}


def _assert_empty(move: Move) -> None:
    assert set(_counts(move.server).values()) == {0}
    with move.server.connect() as conn:  # the numbers start at 1 too
        assert conn.scalar(text("SELECT nextval('securities_id_seq')")) == 1


def _refused(move: Move, capsys, sentence: str, *flags: str) -> None:
    before = _counts(move.server)
    for how in ([], ["--write"]):
        code, _, err = _run(move, capsys, *how, *flags)
        assert code == 1 and sentence in err
    assert _counts(move.server) == before


def _orm_rows(engine: Engine, name: str, ring) -> list[dict]:
    """Every row through the app's own models, which decrypt with `ring`."""
    set_active_key_ring(ring)
    model = MODELS[name]
    columns = [a.key for a in inspect(model).column_attrs]
    made_by_the_key = ("_bidx", "key_version")
    with Session(engine) as s:
        rows = s.query(model).order_by(*inspect(model).primary_key).all()
        return [
            {c: getattr(r, c) for c in columns if not c.endswith(made_by_the_key)} for r in rows
        ]


# ---- the move ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(set(move_ledger_tables.MOVED)))
def test_each_table_arrives_whole(move: Move, capsys, name: str) -> None:
    """Read with the app's own models on both sides, so the tool does not check itself."""
    _move(move, capsys)
    pc = create_sqlite_engine(move.pc)
    try:
        wanted = _orm_rows(pc, name, made.PC_RING)
    finally:
        pc.dispose()
    assert wanted  # a table with no row proves nothing
    for row in wanted:
        for c in move_ledger_tables.USER_COLUMNS.get(name, ()):
            row[c] = row[c] and made.PEOPLE[row[c]]
        if name == "agent_turns":
            row["react_trace"]["asked_by"] = made.PEOPLE[row["react_trace"]["asked_by"]]
    held = _orm_rows(move.server, name, made.SERVER_RING)
    assert sorted(held, key=repr) == sorted(wanted, key=repr)


def test_ids_and_version_numbers_are_kept(move: Move, capsys) -> None:
    _move(move, capsys)
    set_active_key_ring(made.SERVER_RING)
    with Session(move.server) as s:
        kept = {r.id: r.row_version for r in s.query(SecurityModel)}
    assert kept == {4: 2, 7: 1}


def test_what_belongs_to_the_pc_stays_there(move: Move, capsys) -> None:
    out = _move(move, capsys)
    with move.server.connect() as conn:
        for name in ("refresh_tokens", "metrics_events", "metrics_daily", "spend_ledger",
                     "ask_usage", "hosted_key_state"):  # fmt: skip
            assert move_ledger_tables.count(conn, name) == 0
        assert conn.execute(text("SELECT DISTINCT org_id FROM memberships")).all() == [
            ("server-org",)
        ]
    assert "memberships" in out and "Moved and compared: 19 rows" in out


def test_the_pc_ledger_is_not_changed_by_one_byte(move: Move, capsys) -> None:
    def prints() -> dict[str, str]:
        kept = (p for p in config.DATA_DIR.rglob("*") if p.is_file() and ".open" not in p.parts)
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in kept}

    before = prints()
    _move(move, capsys)
    assert {k: v for k, v in prints().items() if not k.endswith(("-wal", "-shm"))} == before


def test_rows_that_are_only_in_the_write_ahead_log_move_too(move: Move, capsys) -> None:
    """FinHive was killed: its last rows are in `finhive.db-wal` and not in the file itself."""
    pc = create_sqlite_engine(move.pc)
    set_active_key_ring(made.PC_RING)
    with Session(pc) as s:
        s.add(SecurityModel(id=8, **made.ledger_row("2026_06_003")))
        s.commit()
        assert move.pc.with_name("finhive.db-wal").stat().st_size > 0
        _move(move, capsys)
    pc.dispose()
    assert _counts(move.server)["securities"] == 3


def test_the_server_rows_open_with_the_server_key_only(move: Move, capsys) -> None:
    _move(move, capsys)
    seen = set()
    with move.server.connect() as conn:
        for name in move_ledger_tables.MOVED:
            columns = Base.metadata.tables[name].columns
            for sealed in (c.name for c in columns if c.name.endswith("_ct")):
                base = sealed.removesuffix("_ct")
                index = column(f"{base}_bidx", LargeBinary)
                raw = column(sealed, LargeBinary)
                wanted = [raw, index] if f"{base}_bidx" in columns else [raw]
                for blob, *rest in conn.execute(select(*wanted).select_from(table(name))):
                    if blob is None:
                        continue
                    with pytest.raises(DecryptionError):
                        decrypt_field(bytes(blob), made.PC_RING.key_data())
                    plain = decrypt_field(bytes(blob), made.SERVER_RING.key_data())
                    seen.add(name)
                    for held in rest:
                        for ring, same in ((made.SERVER_RING, True), (made.PC_RING, False)):
                            wanted_index = compute_blind_index(
                                plain, ring.key_index(), column=base
                            )
                            assert (bytes(held) == wanted_index) is same
    assert seen == {
        "securities", "deposits", "security_history", "reports", "report_records",
        "agent_turns", "person_pans", "pan_events", "report_setups",
    }  # fmt: skip


def test_a_new_row_after_the_move_gets_the_next_number(move: Move, capsys) -> None:
    _move(move, capsys)
    set_active_key_ring(made.SERVER_RING)
    history = made.ledger_row("2026_05_002")
    for name in ("due_period", "status", "is_active", "created_at", "updated_at"):
        del history[name]
    person = {"name": "new person", "pan": "ABCPZ1111K", "key_version": 3}
    new = {
        SecurityModel(**made.ledger_row("2026_07_001")): 8,
        DepositModel(**made.ledger_row("D2026_07_1")): 4,
        SecurityHistoryModel(**history, archived_at=made.WHEN): 2,
        ReportModel(report_id="R3", report_mode="Monthly", created_at=made.WHEN,
                    updated_at=made.WHEN): 3,
        ReportRecordModel(report_id="RPT_20261201_001", borrower_name="a", depositor_name="b",
                          amount=1, extension_period=1, extension_period_unit="months",
                          interest_rate=1, commission_rate=1): 3,
        # Not 3: person 9 was removed on the PC, and the PAN record can still name number 9.
        PersonPanModel(**person): made.REMOVED_PERSON + 1,
        PanEventModel(at=made.WHEN, person_id=2, action="added", user_id="u"): 3,
        ReportSetupModel(list_name="deposits", name="x", mode="Daily", interest_rate="1",
                         commission_rate="1", commission_per="year", period=1, unit="days",
                         tds=False, key_version=3): 2,
    }  # fmt: skip
    assert {type(r).__tablename__ for r in new} == set(move_ledger_tables.numbered_tables())
    with Session(move.server) as s:
        for row, number in new.items():
            s.add(row)
            s.flush()
            assert row.id == number, type(row).__tablename__


def test_the_records_name_the_server_members(move: Move, capsys) -> None:
    _move(move, capsys)
    set_active_key_ring(made.SERVER_RING)
    with Session(move.server) as s:
        report = s.query(ReportModel).filter_by(report_id="RPT_20261201_001").one()
        assert (report.decided_by, report.modified_by) == (made.SERVER_OWNER, made.SERVER_CLERK)
        turn = s.get(AgentTurnModel, "turn-1")
        assert turn.asked_by == turn.react_trace["asked_by"] == made.SERVER_OWNER
        assert {e.user_id for e in s.query(PanEventModel)} == {made.SERVER_OWNER}
        assert s.get(UserPreferencesModel, made.SERVER_OWNER).theme == "dark"


# ---- the dry run -------------------------------------------------------------------------------


def test_the_dry_run_is_the_default_and_writes_nothing(move: Move, capsys) -> None:
    for flags in ([], ["--dry-run"]):
        code, out, err = _run(move, capsys, *flags, *made.MAP)
        assert (code, err) == (0, "")
        assert move_ledger.DRY_RUN_DONE in out
        assert "a real ledger" in out
        assert f"  {'securities':<22}{2:>8}" in out
    _assert_empty(move)


def test_the_dry_run_names_the_people_to_map(move: Move, capsys) -> None:
    code, out, err = _run(move, capsys)
    assert code == 1 and move_ledger.NOT_MAPPED in err
    # Also the PAN events and the preferences: 1 report, 1 question, 2 events, 1 preference.
    assert f"{made.PC_OWNER}  (user 1, owner; rows: 5)  NOT MAPPED" in out
    assert f"{made.PC_CLERK}  (no account now, no role now; rows: 2)  NOT MAPPED" in out


# ---- the refusals ------------------------------------------------------------------------------


def test_a_person_without_a_map_is_refused(move: Move, capsys) -> None:
    _refused(move, capsys, move_ledger.NOT_MAPPED, made.MAP[0])
    _assert_empty(move)


def test_a_map_to_somebody_who_is_no_member_is_refused(move: Move, capsys) -> None:
    stranger = f"--map-user={made.PC_CLERK}=0b000000-0000-4000-8000-000000000099"
    _refused(move, capsys, move_ledger.NOT_A_MEMBER, made.MAP[0], stranger)


def test_a_map_from_nobody_is_refused(move: Move, capsys) -> None:
    nobody = "--map-user=nobody=0b000000-0000-4000-8000-000000000099"
    _refused(move, capsys, move_ledger.UNKNOWN_PC_USER, *made.MAP, nobody)


def test_a_server_without_members_or_with_two_firms_is_refused(move: Move, capsys) -> None:
    with move.server.begin() as conn:
        conn.execute(text("UPDATE memberships SET org_id = 'x' WHERE role = 'bookkeeper'"))
    _refused(move, capsys, move_ledger.SERVER_MANY_ORGS, *made.MAP)
    with move.server.begin() as conn:
        conn.execute(text("DELETE FROM memberships"))
    _refused(move, capsys, move_ledger.SERVER_NO_MEMBERS, *made.MAP)


@pytest.mark.parametrize("name", sorted(move_ledger_tables.MOVED))
def test_one_row_in_any_table_of_the_server_is_a_refusal(move: Move, capsys, name: str) -> None:
    _move(move, capsys)
    with move.server.begin() as conn:
        for other in reversed(move_ledger_tables.moved_in_order()):
            if other != name and not (name == "report_records" and other == "reports"):
                conn.execute(text(f"DELETE FROM {other}"))  # noqa: S608 - a table of the list
    code, _, err = _run(move, capsys, "--write", *made.MAP)
    assert code == 1 and "is not empty" in err and name in err


def test_a_second_move_is_refused_and_doubles_nothing(move: Move, capsys) -> None:
    _move(move, capsys)
    before = pg.ledger_rows(move.server)
    code, _, err = _run(move, capsys, "--write", *made.MAP)
    assert code == 1 and "is not empty" in err
    assert pg.ledger_rows(move.server) == before


def test_an_older_or_an_open_server_is_refused(move: Move, capsys) -> None:
    with move.server.begin() as conn:
        conn.execute(text("ALTER TABLE deposits DISABLE ROW LEVEL SECURITY"))
    _refused(move, capsys, move_ledger.SERVER_WITHOUT_RLS, *made.MAP)
    with move.server.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0021_pan_event_names'"))
    _refused(move, capsys, move_ledger.SERVER_NOT_AT_HEAD, *made.MAP)


def test_a_database_with_nothing_in_it_is_refused(move: Move, capsys) -> None:
    pg.reset_database(move.url)
    code, _, err = _run(move, capsys, "--write", *made.MAP)
    assert code == 1 and move_ledger.SERVER_NOT_AT_HEAD in err


def test_an_upgrade_that_runs_on_the_server_is_waited_for(
    move: Move, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    from finhive_app.infrastructure import alembic_migrations

    monkeypatch.setattr(alembic_migrations, "UPGRADE_LOCK_WAIT_SECONDS", 0.2)
    with move.server.connect() as conn:
        conn.execute(text(f"SELECT pg_advisory_lock({SERVER_UPGRADE_LOCK_KEY})"))
        code, _, err = _run(move, capsys, "--write", *made.MAP)
        conn.execute(text(f"SELECT pg_advisory_unlock({SERVER_UPGRADE_LOCK_KEY})"))
    assert code == 1 and move_ledger.SERVER_BUSY in err


# ---- a fault on the way ------------------------------------------------------------------------


@pytest.mark.parametrize("after", [1, 6, 13])
def test_a_fault_in_the_middle_leaves_the_server_empty(
    move: Move, capsys, monkeypatch: pytest.MonkeyPatch, after: int
) -> None:
    real, calls = move_ledger_tables.write, []

    def fail(connection, name, rows, keys):
        real(connection, name, rows, keys)
        calls.append(name)
        if len(calls) == after:
            raise OSError(f"{made.BORROWER} {made.B64_SERVER}")  # the text must not get out

    monkeypatch.setattr(move_ledger_tables, "write", fail)
    code, _, err = _run(move, capsys, "--write", *made.MAP)
    assert code == 1 and "The move stopped (OSError). The server is as it was." in err
    _assert_empty(move)
    monkeypatch.setattr(move_ledger_tables, "write", real)
    _move(move, capsys)  # and the same command works after it


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE securities SET amount_ct = (SELECT amount_ct FROM deposits)",
        "UPDATE deposits SET borrower_name_bidx = depositor_name_bidx",
        "UPDATE reports SET decided_by = modified_by",
        "UPDATE report_records SET interest_rate = interest_rate + 0.01",
        "UPDATE person_pans SET row_version = row_version + 1",
        "DELETE FROM pan_events WHERE id = 2",
        "UPDATE agent_turns SET key_version = 1",
    ],
)
def test_one_wrong_value_on_the_server_stops_the_move(
    move: Move, capsys, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The comparison sees it, whatever the reason is, and nothing is saved."""
    real = move_ledger_tables.set_sequences

    def spoil(connection, last):
        real(connection, last)
        connection.execute(text(change))

    monkeypatch.setattr(move_ledger_tables, "set_sequences", spoil)
    code, _, err = _run(move, capsys, "--write", *made.MAP)
    assert code == 1 and "does not hold what was sent" in err
    _assert_empty(move)


def test_a_break_at_the_last_step_does_not_claim_that_nothing_was_written(
    move: Move, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = database_url.create_database_engine

    def breaking(url):
        engine = real(url)

        @event.listens_for(engine, "commit")
        def lost(connection):
            if connection.get_isolation_level() != "AUTOCOMMIT":
                raise OSError("connection lost")

        return engine

    monkeypatch.setattr(database_url, "create_database_engine", breaking)
    code, _, err = _run(move, capsys, "--write", *made.MAP)
    assert code == 1 and "it is not known if the move was saved" in err


# ---- the app on the server ---------------------------------------------------------------------

SCREENS = (
    "/api/securities", "/api/securities/2026_06_001",
    "/api/securities/facets?field=borrower_name", "/api/deposits",
    "/api/deposits/D2026_06_1", "/api/reports?status=all", "/api/reports/RPT_20261201_001/records",
    "/api/reports/RPT_20261201_002/records", "/api/people", "/api/people/pan-events",
    "/api/me/preferences",
)  # fmt: skip


def _screens(user_id: str) -> tuple[dict[str, dict], dict]:
    """What the app that starts now answers to its owner; then a search by name, which works only
    with a right blind index."""
    app = create_app(extra_routers=service_routers())
    who = Principal(user_id, "x@invented.example", "org", "Org", Role.OWNER)
    app.dependency_overrides[get_principal] = lambda: who
    with TestClient(app, base_url="http://127.0.0.1") as client:
        answers = {path: client.get(path) for path in SCREENS}
        found = client.post("/api/securities/search", json={"borrower_name": made.BORROWER})
    assert {path: a.status_code for path, a in answers.items()} == dict.fromkeys(SCREENS, 200)
    assert found.status_code == 200, found.text
    DatabaseSession.get_engine().dispose()
    return {path: a.json() for path, a in answers.items()}, found.json()


def test_the_app_on_the_server_shows_the_same_ledger(
    move: Move, capsys, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _move(move, capsys)
    monkeypatch.delenv(config.DATABASE_URL_ENV, raising=False)
    monkeypatch.delenv("FINHIVE_KEY_VERSION", raising=False)
    monkeypatch.delenv("FINHIVE_MASTER_KEY_V1", raising=False)
    on_the_pc = _screens(made.PC_OWNER)
    for name, value in move.env.items():
        monkeypatch.setenv(name, value)
    server_home = tmp_path / "server"  # another computer: no ledger file and no key file
    monkeypatch.setattr(config, "DATA_DIR", server_home)
    monkeypatch.setattr(config, "KEY_FILE", server_home / "encryption" / "master_key.key")
    monkeypatch.setattr(config, "DB_PATH", server_home / "finhive.db")
    on_the_server = _screens(made.SERVER_OWNER)
    assert json.dumps(on_the_server, sort_keys=True) == json.dumps(on_the_pc, sort_keys=True)
    lists, found = on_the_server
    assert len(lists["/api/securities"]["items"]) == 2
    assert len(lists["/api/deposits"]["items"]) == 1
    assert len(lists["/api/reports?status=all"]["items"]) == 2
    assert len(found["items"]) == 2
