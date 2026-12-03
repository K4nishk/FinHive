"""Q38: one spend file per API key, outside every ledger. Both caps count there.

The first test goes through the app's own wiring (`Container.get_spend_meter`) on two
different ledgers, so it names the property the owner asked for: the desktop, the API and a
demo run on other ledgers share ONE count while they use the same key.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
from loan_manager.application.agent.llm_router import (
    DailyCapReachedError,
    SpendLedgerUnavailableError,
)
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

KEY_A = "sk-or-v1-AAAA1111aaaa2222BBBB3333bbbb4444"
KEY_B = "sk-or-v1-ZZZZ9999zzzz8888YYYY7777yyyy6666"
CAP = Decimal("5")
NOON_IST = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)


@pytest.fixture()
def spend_folder(tmp_path: Path) -> Path:
    """The folder `FINHIVE_SPEND_DIR` names in every test (conftest)."""
    return tmp_path / "spend"


def _files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.exists() else []


def _meter_on_ledger(ledger: Path):
    """The app's meter, built the app's way, while the app is on `ledger`."""
    DatabaseSession.initialize(ledger)
    container = Container()
    container.upgrade_ledger()
    return container, container.get_spend_meter()


# -- one count for every ledger -------------------------------------------------------------


def test_two_ledgers_with_one_key_share_one_daily_count_and_one_monthly_total(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY_A)
    first, meter_one = _meter_on_ledger(tmp_path / "one.db")
    meter_one.reserve("turn-1", Decimal("0.40"), CAP, daily_cap=2)
    first.shutdown()

    second, meter_two = _meter_on_ledger(tmp_path / "two.db")  # another ledger, same key
    try:
        assert meter_two.calls_today() == 1  # the first ledger's call is in the count
        assert meter_two.month_to_date_usd() == Decimal("0.400000")
        meter_two.reserve("turn-2", Decimal("0.10"), CAP, daily_cap=2)
        with pytest.raises(DailyCapReachedError):  # 2 of 2, across two ledgers
            meter_two.reserve("turn-3", Decimal("0.10"), CAP, daily_cap=2)
        assert meter_two.month_to_date_usd() == Decimal("0.500000")
    finally:
        second.shutdown()


def test_a_ledger_is_never_written_by_the_count(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY_A)
    container, meter = _meter_on_ledger(tmp_path / "ledger.db")
    try:
        meter.reserve("turn-1", Decimal("0.40"), CAP, daily_cap=50)
        from loan_manager.infrastructure.database.models import SpendLedgerModel
        from sqlalchemy import func, select

        with DatabaseSession.get_session() as session:
            rows = session.execute(select(func.count()).select_from(SpendLedgerModel)).scalar_one()
        assert rows == 0  # the ledger's own spend_ledger table (Alembic 0004) stays unused
    finally:
        container.shutdown()


def test_two_keys_get_two_files_and_two_counts(spend_folder: Path, monkeypatch) -> None:
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    key = {"now": KEY_A}
    meter = KeyedSpendMeter(lambda: key["now"], directory=spend_dir)
    meter.reserve("a1", Decimal("0.40"), CAP, daily_cap=50)
    meter.reserve("a2", Decimal("0.10"), CAP, daily_cap=50)
    key["now"] = KEY_B
    meter.reserve("b1", Decimal("0.05"), CAP, daily_cap=50)

    assert meter.calls_today() == 1 and meter.month_to_date_usd() == Decimal("0.050000")
    key["now"] = KEY_A
    assert meter.calls_today() == 2 and meter.month_to_date_usd() == Decimal("0.500000")
    assert len([p for p in _files(spend_folder) if p.suffix == ".db"]) == 2
    meter.close()


# -- the key never reaches the disk ----------------------------------------------------------


def test_the_key_never_appears_in_the_spend_files_name_or_bytes(
    spend_folder: Path, monkeypatch
) -> None:
    from loan_manager.infrastructure.llm.spend_store import (
        KeyedSpendMeter,
        key_fingerprint,
        spend_dir,
    )

    meter = KeyedSpendMeter(lambda: KEY_A, directory=spend_dir)
    reservation = meter.reserve("turn-1", Decimal("0.40"), CAP, daily_cap=50)
    meter.settle(reservation, Decimal("0.30"))

    files = _files(spend_folder)  # the database, and its -wal / -shm while it is open
    assert files
    fingerprint = hashlib.sha256(KEY_A.encode()).hexdigest()[:16]
    assert key_fingerprint(KEY_A) == fingerprint
    assert any(p.name == f"spend-{fingerprint}.db" for p in files)
    for path in files:
        assert KEY_A not in path.name and KEY_A[-12:] not in path.name
        assert KEY_A.encode() not in path.read_bytes()
        assert KEY_A[-12:].encode() not in path.read_bytes()
    meter.close()
    for path in _files(spend_folder):  # and after the engine has been closed and checkpointed
        assert KEY_A[-12:].encode() not in path.read_bytes()


def test_the_fingerprint_is_sixteen_hex_characters_and_differs_per_key() -> None:
    from loan_manager.infrastructure.llm.spend_store import key_fingerprint

    assert re.fullmatch(r"[0-9a-f]{16}", key_fingerprint(KEY_A))
    assert key_fingerprint(KEY_A) != key_fingerprint(KEY_B)


# -- where the files live --------------------------------------------------------------------


def test_the_spend_dir_override_is_honoured(tmp_path: Path) -> None:
    from loan_manager.infrastructure.llm.spend_store import spend_dir

    chosen = tmp_path / "somewhere" / "else"

    assert spend_dir({"FINHIVE_SPEND_DIR": str(chosen)}) == chosen


def test_the_override_decides_where_the_file_is_made(tmp_path: Path, monkeypatch) -> None:
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    chosen = tmp_path / "chosen"
    monkeypatch.setenv("FINHIVE_SPEND_DIR", str(chosen))
    meter = KeyedSpendMeter(lambda: KEY_A, directory=spend_dir)

    meter.reserve("t", Decimal("0.01"), CAP, daily_cap=50)

    files = _files(chosen)
    assert files and {p.parent for p in files} == {chosen}
    assert not (tmp_path / "spend").exists()  # the test default was not used
    meter.close()


def test_the_default_folder_per_operating_system() -> None:
    from loan_manager.infrastructure.llm.spend_store import default_spend_dir

    mac = default_spend_dir(platform="darwin", environ={}, home=PurePosixPath("/Users/kay"))
    windows = default_spend_dir(
        platform="win32",
        environ={"LOCALAPPDATA": "D:\\Profiles\\kay\\Local"},  # not under the home folder
        home=PureWindowsPath("C:\\Users\\kay"),
    )
    windows_no_variable = default_spend_dir(
        platform="win32", environ={}, home=PureWindowsPath("C:\\Users\\kay")
    )
    linux = default_spend_dir(platform="linux", environ={}, home=PurePosixPath("/home/kay"))

    assert mac == PurePosixPath("/Users/kay/Library/Application Support/FinHive/spend")
    assert windows == PureWindowsPath("D:\\Profiles\\kay\\Local\\FinHive\\spend")
    assert windows_no_variable == PureWindowsPath("C:\\Users\\kay\\AppData\\Local\\FinHive\\spend")
    assert linux == PurePosixPath("/home/kay/.local/state/finhive/spend")


def test_spend_dir_without_an_override_is_the_default_for_this_os(tmp_path: Path) -> None:
    from loan_manager.infrastructure.llm.spend_store import spend_dir

    got = spend_dir({}, platform="darwin", home=tmp_path)

    assert got == tmp_path / "Library" / "Application Support" / "FinHive" / "spend"
    assert not got.exists()  # asking for the path creates nothing


def test_a_blank_override_is_ignored(tmp_path: Path) -> None:
    from loan_manager.infrastructure.llm.spend_store import spend_dir

    assert spend_dir({"FINHIVE_SPEND_DIR": "  "}, platform="linux", home=tmp_path) == (
        tmp_path / ".local" / "state" / "finhive" / "spend"
    )


def test_the_default_folder_is_outside_the_repo_and_the_data_dir() -> None:
    from loan_manager import config
    from loan_manager.infrastructure.llm.spend_store import default_spend_dir

    repo = Path(config.__file__).resolve().parents[2]
    for platform in ("darwin", "win32", "linux"):
        path = Path(default_spend_dir(platform=platform, environ={}, home=Path.home()))
        assert repo not in path.parents and config.DATA_DIR not in path.parents


# -- no key, nothing opened ------------------------------------------------------------------


def test_with_no_key_nothing_creates_or_opens_a_spend_file(spend_folder: Path) -> None:
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    meter = KeyedSpendMeter(lambda: None, directory=spend_dir)

    assert meter.month_to_date_usd() == Decimal(0)
    assert meter.calls_today() == 0
    meter.settle("nothing", Decimal(0))
    with pytest.raises(SpendLedgerUnavailableError):  # a cloud call cannot start without one
        meter.reserve("t", Decimal("0.01"), CAP, daily_cap=50)
    assert not spend_folder.exists()


def test_a_blank_key_is_no_key(spend_folder: Path) -> None:
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    meter = KeyedSpendMeter(lambda: "   ", directory=spend_dir)

    assert meter.calls_today() == 0
    assert not spend_folder.exists()


def test_the_app_with_no_key_set_makes_no_spend_file(
    tmp_path: Path, spend_folder: Path, monkeypatch
) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    container, meter = _meter_on_ledger(tmp_path / "ledger.db")
    try:
        assert meter.month_to_date_usd() == Decimal(0)  # what the Health view asks
        assert meter.calls_today() == 0
    finally:
        container.shutdown()
    assert not spend_folder.exists()


def test_a_local_route_never_opens_a_spend_file_even_with_a_key_set(spend_folder: Path) -> None:
    """Local routes are never counted. With cloud off, or no cloud route enabled, no key is
    looked up at all."""
    from loan_manager.application.agent.llm_router import RouteTier
    from loan_manager.infrastructure.llm.settings import (
        RouterSettings,
        RouteSettings,
        cloud_key_env,
    )
    from loan_manager.infrastructure.llm.spend_store import keyed_spend_meter

    local = RouteSettings(
        name="home-box", tier=RouteTier.LOCAL, model="local", base_url="http://127.0.0.1:8000/v1"
    )
    cloud = RouteSettings(
        name="luna", tier=RouteTier.PRIMARY, model="openai/gpt-6-luna",
        base_url="https://openrouter.ai/api/v1", api_key_env="OPENROUTER_API_KEY",
    )
    environ = {"OPENROUTER_API_KEY": KEY_A}

    local_only = keyed_spend_meter(RouterSettings(routes=(local,)), environ=environ)
    cloud_off = keyed_spend_meter(
        RouterSettings(allow_cloud=False, routes=(cloud,)), environ=environ
    )

    assert cloud_key_env(RouterSettings(routes=(local, cloud))) == "OPENROUTER_API_KEY"
    for meter in (local_only, cloud_off):
        assert meter.calls_today() == 0
        with pytest.raises(SpendLedgerUnavailableError):
            meter.reserve("t", Decimal("0.01"), CAP, daily_cap=50)
    assert not spend_folder.exists()


# -- the file makes its own schema, under the same lock rules --------------------------------


def test_the_spend_file_makes_its_own_schema_on_first_use(spend_folder: Path) -> None:
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir
    from sqlalchemy import create_engine, inspect

    meter = KeyedSpendMeter(lambda: KEY_A, directory=spend_dir)
    assert meter.calls_today() == 0  # the first reading makes the file

    (path,) = [p for p in _files(spend_folder) if p.suffix == ".db"]
    engine = create_engine(f"sqlite:///{path}")
    assert inspect(engine).get_table_names() == ["spend_ledger"]
    engine.dispose()
    meter.close()


def test_a_second_start_on_an_existing_spend_file_keeps_its_rows(spend_folder: Path) -> None:
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    first = KeyedSpendMeter(lambda: KEY_A, directory=spend_dir, now=lambda: NOON_IST)
    first.reserve("t1", Decimal("0.40"), CAP, daily_cap=50)
    first.close()

    second = KeyedSpendMeter(lambda: KEY_A, directory=spend_dir, now=lambda: NOON_IST)

    assert second.calls_today() == 1 and second.month_to_date_usd() == Decimal("0.400000")
    second.close()


def test_the_count_and_the_reservation_take_one_write_lock(
    spend_folder: Path, monkeypatch
) -> None:
    """`BEGIN IMMEDIATE` (the engine's `begin` event in session.py) opens the one
    transaction that counts the day and the month and writes the row."""
    from loan_manager.infrastructure.llm import spend_store
    from sqlalchemy import event

    statements: list[str] = []
    real = spend_store.create_sqlite_engine

    def watching(path):
        engine = real(path)

        @event.listens_for(engine, "before_cursor_execute")
        def note(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
            statements.append(statement if statement.startswith("BEGIN") else statement.split()[0])

        return engine

    monkeypatch.setattr(spend_store, "create_sqlite_engine", watching)
    meter = spend_store.KeyedSpendMeter(lambda: KEY_A, directory=spend_store.spend_dir)
    meter.calls_today()  # opens the file and makes its schema
    statements.clear()

    meter.reserve("t1", Decimal("0.01"), CAP, daily_cap=50)

    assert statements[0] == "BEGIN IMMEDIATE"
    assert statements.count("BEGIN IMMEDIATE") == 1  # one transaction: count, check, write
    assert "SELECT" in statements[: statements.index("INSERT")]  # counted first, then written
    meter.close()


def test_the_spend_store_writes_no_raw_sql() -> None:
    from loan_manager.infrastructure.llm import spend_store

    source = Path(spend_store.__file__).read_text(encoding="utf-8")

    assert "exec_driver_sql" not in source
    assert re.search(r"(?<![\w])text\(", source) is None


def test_the_container_closes_the_spend_files_on_shutdown(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY_A)
    container, meter = _meter_on_ledger(tmp_path / "ledger.db")
    meter.reserve("t1", Decimal("0.01"), CAP, daily_cap=50)

    container.shutdown()

    assert meter._open == {}  # every engine disposed; a second shutdown is harmless
    container.shutdown()


# -- the tripwire sees the real per-user folder ------------------------------------------------


def test_the_real_ledger_tripwire_also_watches_the_real_spend_folder(
    tmp_path: Path, monkeypatch
) -> None:
    from tests import conftest

    watched = tmp_path / "real-spend"
    monkeypatch.setattr(conftest, "_REAL_SPEND_DIRS", (watched,))
    before = conftest._ledger_fingerprint()
    watched.mkdir()
    (watched / "spend-0123456789abcdef.db").write_bytes(b"x")

    after = conftest._ledger_fingerprint()

    assert before[str(watched)] is None
    assert after[str(watched)] is not None and after != before
    # and the folders it watches by default are the per-OS default, not a test folder
    monkeypatch.undo()
    assert conftest._REAL_SPEND_DIRS
    assert all(str(tmp_path) not in str(p) for p in conftest._REAL_SPEND_DIRS)


# -- review S2: one key for every cloud route ----------------------------------------------


def _two_cloud_routes(second_key_env: str):
    from loan_manager.application.agent.llm_router import RouteTier
    from loan_manager.infrastructure.llm.settings import RouterSettings, RouteSettings

    return RouterSettings(
        routes=(
            RouteSettings(
                name="luna", tier=RouteTier.PRIMARY, model="openai/gpt-6-luna",
                base_url="https://openrouter.ai/api/v1", api_key_env="OPENROUTER_API_KEY",
            ),
            RouteSettings(
                name="sol", tier=RouteTier.STEP_UP, model="openai/gpt-6.1-sol",
                base_url="https://openrouter.ai/api/v1", api_key_env=second_key_env,
            ),
        )
    )


def test_routes_on_two_different_keys_are_refused_before_any_client_is_built() -> None:
    from loan_manager.application.agent.llm_port import LLMConfigError
    from loan_manager.infrastructure.llm.router_factory import build_router
    from loan_manager.infrastructure.llm.settings import LLMSettings, cloud_key_env

    settings = _two_cloud_routes("OPENROUTER_SOL_KEY")
    built: list[object] = []

    with pytest.raises(LLMConfigError, match="same api_key_env"):
        cloud_key_env(settings)
    with pytest.raises(LLMConfigError, match="same api_key_env"):
        build_router(
            settings,
            LLMSettings(
                base_url="https://openrouter.ai/api/v1", model="openai/gpt-6-luna",
                api_key_env="OPENROUTER_API_KEY", max_steps=6, timeout_s=60,
            ),
            object(),  # never reached
            client_factory=lambda *a, **k: built.append(1),
        )
    assert built == []  # refused before any client was made


def test_the_meter_of_mixed_keys_counts_nothing_and_refuses_every_reservation(
    spend_folder: Path,
) -> None:
    from loan_manager.infrastructure.llm.spend_store import keyed_spend_meter

    meter = keyed_spend_meter(
        _two_cloud_routes("OPENROUTER_SOL_KEY"),
        environ={"OPENROUTER_API_KEY": KEY_A, "OPENROUTER_SOL_KEY": KEY_B},
    )

    assert meter.calls_today() == 0  # a screen still renders
    with pytest.raises(SpendLedgerUnavailableError):  # but no call can be reserved in any file
        meter.reserve("t", Decimal("0.01"), CAP, daily_cap=50)
    assert not spend_folder.exists()


def test_routes_on_one_key_are_still_accepted() -> None:
    from loan_manager.infrastructure.llm.settings import cloud_key_env

    assert cloud_key_env(_two_cloud_routes("OPENROUTER_API_KEY")) == "OPENROUTER_API_KEY"


# -- review S3: an unusable spend file is refused, never read as zero ------------------------


def test_a_strict_reading_of_a_corrupt_spend_file_raises_and_a_plain_one_shows_zero(
    spend_folder: Path,
) -> None:
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_file_for

    spend_folder.mkdir(parents=True)
    spend_file_for(KEY_A, spend_folder).write_bytes(b"not a database" * 200)
    meter = KeyedSpendMeter(lambda: KEY_A, directory=lambda: spend_folder)

    assert meter.calls_today() == 0  # for a screen: nothing to show
    with pytest.raises(SpendLedgerUnavailableError):
        meter.calls_today(strict=True)  # for a pre-flight: no count, no run
    with pytest.raises(SpendLedgerUnavailableError):
        meter.reserve("t", Decimal("0.01"), CAP, daily_cap=50)
    assert meter.unavailable_count == 1  # the reservation; the strict reading is not counted twice
    meter.close()


# -- review S4: the window is UTC whatever clock the caller passes ------------------------------


def test_a_clock_west_of_utc_stores_utc_too(spend_folder: Path) -> None:
    from datetime import timedelta

    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    # 12:00 in UTC-12 is 00:00 UTC on the 16th, which is 05:30 IST on the 16th
    west = timezone(timedelta(hours=-12))
    meter = KeyedSpendMeter(
        lambda: KEY_A, directory=spend_dir, now=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=west)
    )
    meter.reserve("t1", Decimal("0.01"), CAP, daily_cap=1)

    with pytest.raises(DailyCapReachedError):
        meter.reserve("t2", Decimal("0.01"), CAP, daily_cap=1)
    assert meter.calls_today() == 1
    meter.close()


def test_a_clock_in_another_zone_stores_utc_so_the_daily_cap_still_holds(
    spend_folder: Path,
) -> None:
    from loan_manager.application.agent.llm_router import IST
    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    ist_clock = lambda: datetime(2026, 12, 15, 23, 30, tzinfo=IST)  # noqa: E731 - 18:00 UTC
    meter = KeyedSpendMeter(lambda: KEY_A, directory=spend_dir, now=ist_clock)

    for n in range(2):
        meter.reserve(f"t{n}", Decimal("0.01"), CAP, daily_cap=2)
    with pytest.raises(DailyCapReachedError):
        meter.reserve("t3", Decimal("0.01"), CAP, daily_cap=2)

    assert meter.calls_today() == 2
    assert meter.month_to_date_usd() == Decimal("0.020000")
    meter.close()


# -- review B1: live tests are opt-in, and only an opted-in live test may spend for real -------


def test_without_the_opt_in_the_tripwire_watches_the_real_spend_folder_even_if_a_key_is_set(
    tmp_path: Path, monkeypatch
) -> None:
    from tests import conftest

    watched = tmp_path / "real-spend"
    monkeypatch.setattr(conftest, "_REAL_SPEND_DIRS", (watched,))
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY_A)  # a key alone opts nothing in
    monkeypatch.delenv("FINHIVE_LIVE_TESTS", raising=False)

    assert str(watched) in conftest._ledger_fingerprint()
    monkeypatch.setenv("FINHIVE_LIVE_TESTS", "0")
    assert str(watched) in conftest._ledger_fingerprint()
    monkeypatch.setenv("FINHIVE_LIVE_TESTS", "1")  # the owner asked for live tests
    assert str(watched) not in conftest._ledger_fingerprint()


def test_only_an_opted_in_live_test_is_let_out_of_the_tmp_spend_folder() -> None:
    from types import SimpleNamespace

    from tests import conftest

    live = SimpleNamespace(get_closest_marker=lambda name: object() if name == "llm" else None)
    plain = SimpleNamespace(get_closest_marker=lambda name: None)
    opted_in, not_opted_in = {"FINHIVE_LIVE_TESTS": "1"}, {"OPENROUTER_API_KEY": KEY_A}

    assert conftest._live_test_keeps_the_real_spend_dir(live, opted_in) is True
    assert conftest._live_test_keeps_the_real_spend_dir(live, not_opted_in) is False  # key only
    assert conftest._live_test_keeps_the_real_spend_dir(plain, opted_in) is False  # not live


def test_a_clock_set_back_a_day_still_counts_the_newer_rows(spend_folder: Path) -> None:
    """Review N4: the count has no upper bound, so a wrong clock fails towards fewer calls."""
    from datetime import timedelta

    from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

    clock = {"now": NOON_IST}
    meter = KeyedSpendMeter(lambda: KEY_A, directory=spend_dir, now=lambda: clock["now"])
    meter.reserve("t1", Decimal("0.01"), CAP, daily_cap=5)

    clock["now"] = NOON_IST - timedelta(days=1)  # the clock is set back

    assert meter.calls_today() == 1
    meter.close()
