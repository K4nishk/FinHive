"""`tools.move_ledger`: the decision about each table, and every refusal that comes before the
server database is opened. The move itself is in tests/integration/test_move_ledger_on_postgres.py.
"""

from __future__ import annotations

import base64
import sqlite3
from contextlib import closing

import pytest
from finhive_app import config
from finhive_app.infrastructure import single_instance
from finhive_app.infrastructure.database import database_url
from finhive_app.infrastructure.database.models import Base
from finhive_app.infrastructure.security import key_rotation
from finhive_app.infrastructure.security.key_provider import replace_key_file
from finhive_app.tools import move_ledger, move_ledger_tables
from sqlalchemy import Column, Integer, MetaData, Table

from tests import move_ledger_support as made

UNREACHABLE = "postgresql://leaky_user:leaky_pw@127.0.0.1:47111/leaky_db?connect_timeout=2"
ENV = {config.DATABASE_URL_ENV: UNREACHABLE, **made.SERVER_KEYS}


@pytest.fixture
def pc():
    return made.make_pc_ledger()


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def spy(url):
        calls.append(1)
        raise OSError("leaky_user leaky_pw")

    monkeypatch.setattr(database_url, "create_database_engine", spy)
    return calls


def _refused(capsys, opened, sentence: str, *flags: str, env=ENV) -> None:
    code = move_ledger.main(list(flags), env=env)
    out = capsys.readouterr()
    assert (code, out.out, opened) == (1, "", [])
    assert sentence in out.err
    assert "Nothing was written." in out.err
    for secret in (*made.SECRETS, "leaky"):
        assert secret not in out.err


# ---- the decisions -----------------------------------------------------------------------------


def test_every_table_has_a_decision() -> None:
    """You added a table? Put it in MOVED or in NOT_MOVED of move_ledger_tables.py, with why."""
    assert move_ledger_tables.undecided() == set()
    assert not move_ledger_tables.MOVED.keys() & move_ledger_tables.NOT_MOVED.keys()


def test_a_table_without_a_decision_stops_the_command(
    pc, monkeypatch: pytest.MonkeyPatch, capsys, opened
) -> None:
    grown = MetaData()
    Table("brand_new_list", grown, Column("id", Integer, primary_key=True))

    class NewBase:
        metadata = grown

    monkeypatch.setattr(move_ledger_tables, "SpendBase", NewBase)
    assert "brand_new_list" in move_ledger_tables.undecided()
    _refused(capsys, opened, move_ledger.UNDECIDED)


def test_every_column_that_names_a_person_is_mapped() -> None:
    """You added a column with a user id? Put it in USER_COLUMNS. A column with another meaning
    and such a name: put it in the exception below."""
    not_a_person: set[tuple[str, str]] = set()
    found = {
        (name, c.name)
        for name in move_ledger_tables.MOVED
        for c in Base.metadata.tables[name].columns
        if c.name.endswith("_by") or "user_id" in c.name
    }
    listed = {(n, c) for n, columns in move_ledger_tables.USER_COLUMNS.items() for c in columns}
    assert found - not_a_person == listed


def test_the_made_up_ledger_fills_every_column_of_every_table(pc) -> None:
    """The move is only proven for what the made-up ledger holds."""
    with closing(sqlite3.connect(pc)) as conn:
        empty = [
            f"{name}.{c.name}"
            for name in move_ledger_tables.MOVED
            for c in Base.metadata.tables[name].columns
            if not conn.execute(f"SELECT count({c.name}) FROM {name}").fetchone()[0]  # noqa: S608
        ]
    assert empty == []


# ---- the refusals ------------------------------------------------------------------------------


@pytest.mark.parametrize("pair", ["x", "x=", "=" + made.SERVER_OWNER, "x=not-a-uuid"])
def test_a_wrong_map_is_refused(pc, capsys, opened, pair: str) -> None:
    _refused(capsys, opened, move_ledger.BAD_MAP, f"--map-user={pair}")


def test_two_pc_users_cannot_become_one_member(pc, capsys, opened) -> None:
    both = [f"--map-user={who}={made.SERVER_OWNER}" for who in made.PEOPLE]
    _refused(capsys, opened, move_ledger.MAP_TWICE, *both)


def test_no_ledger_is_refused_and_none_is_made(capsys, opened) -> None:
    _refused(capsys, opened, move_ledger.NO_LEDGER)
    assert not config.DATA_DIR.exists()


def test_a_file_that_is_no_ledger_is_refused(pc, capsys, opened) -> None:
    pc.write_bytes(b"not a database, " * 100)
    _refused(capsys, opened, move_ledger.NOT_READ)


def test_an_open_finhive_is_refused(pc, capsys, opened) -> None:
    slot = single_instance.claim(config.DATA_DIR)
    try:
        _refused(capsys, opened, move_ledger.STILL_OPEN)
    finally:
        slot.release()


def test_the_data_folder_is_free_again_after_a_refusal(pc, capsys, opened) -> None:
    assert move_ledger.main([], env=ENV) == 1
    single_instance.claim(config.DATA_DIR).release()


def test_a_server_address_is_needed(pc, capsys, opened) -> None:
    _refused(capsys, opened, move_ledger.NO_ADDRESS, env=made.SERVER_KEYS)


def test_the_address_follows_the_tls_rules_of_the_app(pc, capsys, opened) -> None:
    far = {**ENV, config.DATABASE_URL_ENV: "postgresql://leaky:leaky@db.example.com/leaky"}
    _refused(capsys, opened, "sslmode=verify-full", env=far)


@pytest.mark.parametrize(
    "keys",
    [
        {},
        {"FINHIVE_KEY_VERSION": "3"},
        {"FINHIVE_MASTER_KEY_V3": made.B64_SERVER},
        {"FINHIVE_KEY_VERSION": "3", "FINHIVE_MASTER_KEY_V3": "short"},
    ],
)
def test_the_server_key_is_needed(pc, capsys, opened, keys) -> None:
    env = {config.DATABASE_URL_ENV: UNREACHABLE, **keys}
    _refused(capsys, opened, move_ledger.SERVER_KEY_NOT_USABLE, env=env)


def test_the_pc_key_may_not_be_the_server_key(pc, capsys, opened) -> None:
    env = {**ENV, "FINHIVE_KEY_VERSION": "1", "FINHIVE_MASTER_KEY_V1": made.B64_PC}
    _refused(capsys, opened, move_ledger.SAME_KEY, env=env)


def test_without_the_pc_key_it_is_refused_and_no_key_is_made(pc, capsys, opened) -> None:
    config.KEY_FILE.unlink()
    _refused(capsys, opened, move_ledger.PC_KEY_NOT_USABLE)
    assert not config.KEY_FILE.exists()


def test_a_pc_key_from_the_environment_has_its_own_names(pc, capsys, opened) -> None:
    config.KEY_FILE.unlink()
    env = {**ENV, "FINHIVE_PC_KEY_VERSION": "1", "FINHIVE_PC_MASTER_KEY_V1": made.B64_PC}
    assert move_ledger.main([], env=env) == 1
    assert opened == [1]  # the ledger was read; only the server is not there
    err = capsys.readouterr().err
    assert move_ledger.NOT_OPENED in err and "leaky" not in err


def test_a_wrong_pc_key_is_refused(pc, capsys, opened) -> None:
    other = base64.b64encode(b"\x63" * 32).decode()
    env = {**ENV, "FINHIVE_PC_KEY_VERSION": "1", "FINHIVE_PC_MASTER_KEY_V1": other}
    _refused(capsys, opened, move_ledger.PC_UNREADABLE, env=env)


def test_an_older_ledger_is_refused(pc, capsys, opened) -> None:
    with closing(sqlite3.connect(pc)) as conn:
        conn.execute("UPDATE alembic_version SET version_num = '0021_pan_event_names'")
        conn.commit()
    _refused(capsys, opened, move_ledger.PC_NOT_AT_HEAD)


def test_an_unfinished_rotation_is_refused(pc, capsys, opened) -> None:
    """The key file already holds key 2 and says so, but no row has moved."""
    values = {"FINHIVE_KEY_VERSION": "2", "FINHIVE_MASTER_KEY_V1": made.B64_PC}
    values["FINHIVE_MASTER_KEY_V2"] = base64.b64encode(b"\x64" * 32).decode()
    replace_key_file(config.KEY_FILE, values)
    _refused(capsys, opened, move_ledger.PC_ROTATION)
    # The note beside the key says "finished", and one row is still under key 1.
    state = {"version": 2, "reencrypted": True}
    key_rotation._save_state(key_rotation._state_path(config.KEY_FILE), state)
    _refused(capsys, opened, move_ledger.PC_ROTATION)


def test_report_rows_without_a_report_are_refused(pc, capsys, opened) -> None:
    with closing(sqlite3.connect(pc)) as conn:
        conn.execute("DELETE FROM reports WHERE report_id = 'RPT_20261201_002'")
        conn.commit()
    _refused(capsys, opened, move_ledger.PC_LOOSE_ROWS)


def test_the_address_and_the_key_are_asked_for_and_not_shown(
    pc, monkeypatch: pytest.MonkeyPatch, capsys, opened
) -> None:
    answers = iter([UNREACHABLE, made.B64_SERVER])
    asked: list[str] = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: "3")
    monkeypatch.setattr("getpass.getpass", lambda p: asked.append(p) or next(answers))
    assert move_ledger.main([], env={}) == 1
    assert opened == [1] and len(asked) == 2
    out = capsys.readouterr()
    assert "leaky" not in out.out + out.err and made.B64_SERVER not in out.out + out.err


def test_no_argument_takes_a_key_or_an_address() -> None:
    flags = {o for action in move_ledger._parser()._actions for o in action.option_strings}
    assert flags == {"-h", "--help", "--map-user", "--dry-run", "--write"}
