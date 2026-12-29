"""Seed a demo SQLite database with synthetic security data (KCH-231).

Goes through the encrypting repository like any other write path -- there is
no raw `INSERT` here, so the produced file is exactly what the app itself
would have written via `CreateSecurity`/`MarkPaidoff`, encryption included (ARB
D-15). `assert_seed_target` is what keeps this from ever touching the live
`data/finhive.db`.

Run: `python -m finhive_app.infrastructure.seed --db <a folder of its own>/demo.db`
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from finhive_app import config
from finhive_app.container import Container
from finhive_app.domain.entities.security import Security
from finhive_app.domain.services.reference_id_service import ReferenceIdService
from finhive_app.domain.services.status_engine import StatusEngine
from finhive_app.domain.value_objects.money import Money
from finhive_app.domain.value_objects.reference_id import ReferenceId
from finhive_app.infrastructure.auth.accounts_home import (
    MembershipsUnreadable,
    is_demo_file,
    read_memberships,
    write_memberships,
)
from finhive_app.infrastructure.database.models import Base
from finhive_app.infrastructure.database.session import create_sqlite_engine
from finhive_app.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from finhive_app.infrastructure.logging.logger import get_logger
from finhive_app.infrastructure.security.key_provider import KeyConfigurationError
from finhive_app.infrastructure.seed.demo_fixture import (
    DEMO_BOOK,
    DEMO_DEPOSITS,
    DEMO_REPORT_REFS,
    DEMO_SECURITIES,
    FIXTURE_TODAY,
    FixtureSecurity,
)
from finhive_app.infrastructure.seed.demo_marker import mark_demo_ledger

logger = get_logger(__name__)

_SIDECAR_SUFFIXES = ("", "-wal", "-shm")


def _log_cli(level: int, message: str) -> None:
    """CLI-facing message (error OR the success line), through `get_logger`
    (BRIEF: no `print()` in production code) instead of `print()`.

    A `logging.StreamHandler()` constructed fresh right here, used once and
    torn down, rather than one attached permanently at import/setup time:
    `StreamHandler` binds `sys.stderr` at CONSTRUCTION, so a handler built
    once and kept around would go stale the moment anything later replaces
    `sys.stderr` (pytest's `capsys` does exactly that, per test). Building it
    at the point of use always picks up whichever `sys.stderr` is current.

    `main()` never calls `setup_logging()` (that is the GUI app's job, not a
    one-shot CLI's), so `logger` otherwise has no handler at all AND no level
    of its own -- a bare `logger.info(...)` on the success path is silently
    swallowed twice over: no handler to write it, and (`Logger.getEffectiveLevel`
    walking up to the root logger's default `WARNING`) filtered out before a
    handler would even matter, since `INFO` < `WARNING`. A successful run of
    `python -m finhive_app.infrastructure.seed` printed nothing (KCH-231 fix
    cycle 2, item 2). Both the error path (`ERROR` already clears the default
    `WARNING` threshold on its own) and the success path (`INFO` does not, so
    this also lowers the logger's own level for the duration of the call) go
    through this one helper so they share the fix.
    """
    handler = logging.StreamHandler()
    logger.addHandler(handler)
    previous_level = logger.level
    if not logger.isEnabledFor(level):
        logger.setLevel(level)
    try:
        logger.log(level, message)
    finally:
        logger.setLevel(previous_level)
        logger.removeHandler(handler)


def _log_cli_error(message: str) -> None:
    _log_cli(logging.ERROR, message)


class SeedRefused(RuntimeError):
    """The requested `--db` target is unsafe to seed: it IS, or resolves to,
    the protected (live) database, or it already holds data and `--replace`
    was not given.
    """


def assert_seed_target(
    db_path: Path,
    *,
    protected: Path | None = None,
    replace: bool = False,
    before_delete: Callable[[], None] | None = None,
) -> None:
    """Refuse to seed onto `protected`, by identity, not by path spelling.

    `protected` defaults to `config.DEFAULT_DB_PATH`, read through the
    `config` MODULE (not imported by value at module load) and resolved at
    CALL time -- a `None` default plus `config.DEFAULT_DB_PATH` inside the
    body, rather than `protected: Path = DEFAULT_DB_PATH` in the signature.
    A default argument value is bound once, when this function is DEFINED
    (import time); binding it to the name imported by value froze in
    whatever `DEFAULT_DB_PATH` was at that moment, so a test (or a future
    caller) that does `monkeypatch.setattr(config, "DEFAULT_DB_PATH", ...)`
    to redirect the protected path never reached this function at all --
    `assert_seed_target`/`main()` kept comparing against the real, frozen
    default regardless (KCH-231 review 1, item 1a). Reading `config.
    DEFAULT_DB_PATH` from inside the function body looks it up fresh on
    every call.

    Two independent checks, because either alone misses a case the other
    catches:

    * Resolved-path equality (`Path.resolve()`) -- catches `--db
      data/finhive.db` from a different working directory, `~/…`, `..`, etc.
    * `os.path.samefile` -- catches a symlink at a DIFFERENT path that
      ultimately points at `protected` (e.g. through a bind mount), which a
      pure string/resolve comparison can miss. Only attempted when both
      paths exist, which is `samefile`'s own precondition.

    Both checks run against `protected` (which defaults to `config.
    DEFAULT_DB_PATH`, as above) AND, always and separately, against `config.
    DB_PATH` -- also read fresh from the `config` module at call time, same
    reasoning. `DB_PATH` is the file the real app actually opens
    (`config.resolve_db_path`: `FINHIVE_DB_PATH` if set, else
    `DEFAULT_DB_PATH`), so when `FINHIVE_DB_PATH` points somewhere other than
    `DEFAULT_DB_PATH` it names a SECOND live database that is just as
    protected as the default one; checking `DEFAULT_DB_PATH` alone would let
    `--db` collide with it (KCH-231 fix cycle 2, item 4).

    A `db_path` that already exists and is non-empty is refused unless
    `replace=True`, in which case the file and its `-wal`/`-shm` sidecars
    (WAL journalling, KCH-231) are removed before the caller creates a fresh
    engine over the same path. `before_delete` runs after every refusal and before
    the first file goes: it is how a reseed reads what it must keep.
    """
    protected = config.DEFAULT_DB_PATH if protected is None else protected
    db_resolved = db_path.expanduser().resolve()

    for live_db in (protected, config.DB_PATH):
        live_resolved = live_db.expanduser().resolve()

        if db_resolved == live_resolved:
            raise SeedRefused(
                f"refusing to seed {db_path} -- it resolves to the protected "
                f"database {live_db}. Pass a different --db path."
            )

        if db_path.exists() and live_db.exists():
            try:
                if os.path.samefile(db_path, live_db):
                    raise SeedRefused(
                        f"refusing to seed {db_path} -- it is the same file as "
                        f"the protected database {live_db} (symlink)."
                    )
            except OSError:
                pass

    if db_path.exists() and db_path.stat().st_size > 0:
        if not replace:
            raise SeedRefused(
                f"{db_path} already exists and is not empty -- pass --replace "
                "to overwrite it, or choose a different --db path."
            )
        if before_delete is not None:
            before_delete()
        for suffix in _SIDECAR_SUFFIXES:
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                sidecar.unlink()


def seed(
    session_factory: Callable[[], Session],
    *,
    today: date,
    securities: Sequence[FixtureSecurity] = DEMO_SECURITIES,
) -> int:
    """Write every row of `securities` (default `DEMO_SECURITIES`) through the encrypting
    repository, in one `SqlAlchemyUnitOfWork` / one commit.

    `today` pins `StatusEngine.compute` and `created_at` -- never
    `date.today()`, so the seeded statuses are reproducible regardless of
    when this actually runs (ARB: seeded data is synthetic-only). A row with
    a `paidoff_date` is archived to `security_history` and marked inactive, same
    as the real approve-report path (`approve_report.py`), then excluded
    from `get_all_active` like any other paid-off security.

    Returns the number of `securities` rows written (27 for `DEMO_SECURITIES` today;
    the archived-but-paidoff row is included in the count, not the active
    total).
    """
    session = session_factory()
    uow = SqlAlchemyUnitOfWork(session)
    created_at = datetime.combine(today, time(9, 0))
    last_order_by_year_month: dict[str, int] = {}
    count = 0

    try:
        for fixture in securities:
            year, month, order = ReferenceIdService.parse(fixture.ref)
            year_month = ReferenceIdService.year_month_key(year, month)
            last_order_by_year_month[year_month] = max(
                last_order_by_year_month.get(year_month, 0), order
            )

            status = StatusEngine.compute(fixture.giving_date, fixture.due_date, today)
            security = Security(
                id=None,
                reference_id=ReferenceId(fixture.ref),
                borrower_name=fixture.borrower_name,
                borrower_group=fixture.borrower_group,
                depositor_name=fixture.depositor_name,
                depositor_group=fixture.depositor_group,
                amount=Money(fixture.amount),
                giving_date=fixture.giving_date,
                due_period=fixture.due_period,
                due_date=fixture.due_date,
                status=status,
                is_active=True,
                created_at=created_at,
                updated_at=created_at,
            )
            saved = uow.securities.add(security)
            count += 1

            if fixture.paidoff_date is not None:
                uow.history.archive(saved, fixture.paidoff_date)
                uow.securities.set_inactive(fixture.ref)

        for year_month, last_order in last_order_by_year_month.items():
            uow.security_meta.set_last_order(year_month, last_order)
        mark_demo_ledger(
            uow.security_meta
        )  # the hosted service starts only on a marked ledger (T12)

        uow.commit()
    except Exception:
        uow.rollback()
        raise
    finally:
        session.close()

    return count


def make_demo_report(session_factory: Callable[[], Session]) -> str:
    """Write the demo's one Pending report, through the same use case the Reports screen uses
    (`GenerateCalculatedReport`): the four `DEMO_REPORT_REFS` securities, 3 months at 12%
    interest and 3% commission, so one borrower shows a Total over several rows (Q196). Returns
    its report id."""
    from finhive_app.application.dtos.calculation_dto import CalculationRequestDTO
    from finhive_app.application.dtos.security_dto import SecurityFilterDTO
    from finhive_app.application.event_bus import EventBus
    from finhive_app.application.use_cases.reports.generate_calculated_report import (
        GenerateCalculatedReport,
    )
    from finhive_app.domain.value_objects.status import CalculationMode, ExtensionPeriodUnit

    request = CalculationRequestDTO(
        mode=CalculationMode.MONTHLY,
        filters=SecurityFilterDTO(),
        interest_rate=Decimal("12"),
        commission_rate=Decimal("3"),
        extension_period=3,
        extension_period_unit=ExtensionPeriodUnit.MONTHS,
        reference_ids=list(DEMO_REPORT_REFS),
    )
    use_case = GenerateCalculatedReport(
        lambda: SqlAlchemyUnitOfWork(session_factory()), EventBus()
    )
    return use_case.execute(request).report_id


def make_demo_deposits(session_factory: Callable[[], Session], *, today: date) -> None:
    """Write `DEMO_DEPOSITS` through the use case the Deposits screen uses, ids included."""
    from finhive_app.application.deposit_list import deposit_uow
    from finhive_app.application.dtos.security_dto import SecurityCreateDTO
    from finhive_app.application.event_bus import EventBus
    from finhive_app.application.interfaces.clock import FixedClock
    from finhive_app.application.use_cases.securities.create_security import CreateSecurity
    from finhive_app.domain.services.reference_id_service import DepositReferenceIdService

    create = CreateSecurity(
        deposit_uow(lambda: SqlAlchemyUnitOfWork(session_factory())),
        DepositReferenceIdService(),
        EventBus(),
        FixedClock(today),
    )
    for row in DEMO_DEPOSITS:
        create.execute(SecurityCreateDTO(**row))


def seed_demo_book(session_factory: Callable[[], Session], *, today: date) -> int:
    """What every demo seeder writes: `DEMO_BOOK` (the 27 demo securities and the demo
    report's four), the Pending report made of those four, and `DEMO_DEPOSITS`. Returns the number
    of securities."""
    count = seed(session_factory, today=today, securities=DEMO_BOOK)
    make_demo_report(session_factory)
    make_demo_deposits(session_factory, today=today)
    return count


SERVER_LEDGER_NOT_EMPTY = (
    "Refusing to seed: the database in {env} already holds securities or a demo mark. "
    "Seeding writes the same references again, so it only runs on an empty ledger."
)


def _server_ledger_is_empty(session_factory: Callable[[], Session]) -> bool:
    """True when the server ledger holds no security, no archived security, no deposit and no demo
    mark: an unseeded ledger is the only one this may write to."""
    from sqlalchemy import func, select

    from finhive_app.infrastructure.database.models import (
        DepositMetaModel,
        DepositModel,
        SecurityHistoryModel,
        SecurityMetaModel,
        SecurityModel,
    )

    session = session_factory()
    try:
        return all(
            session.scalar(select(func.count()).select_from(model)) == 0
            for model in (
                SecurityModel,
                SecurityHistoryModel,
                SecurityMetaModel,
                DepositModel,
                DepositMetaModel,
            )
        )
    finally:
        session.close()


def _seed_server_ledger(args: argparse.Namespace) -> int:
    """`FINHIVE_DATABASE_URL` is set: write the demo ledger and its demo mark into that database
    (STACK-FIX, PG review S1), so the hosted service passes the T12 gate on a Postgres ledger.

    There is no file to protect, so the guards differ: `--db` and `--replace` are refused (a
    server ledger is never wiped from here), and a ledger that holds anything is refused. The key
    comes from the environment only (`get_key_ring`), and no message names the host, the user or
    the password."""
    from finhive_app.infrastructure.database.database_url import DatabaseUrlError
    from finhive_app.infrastructure.database.schema import LedgerInPublicSchemaError
    from finhive_app.infrastructure.database.session import DatabaseSession

    if args.replace:
        _log_cli_error(
            f"Refusing to seed: {config.DATABASE_URL_ENV} is set, so the demo data goes into "
            "that database, and a server ledger is never replaced. Do not pass --replace."
        )
        return 1
    today = date.fromisoformat(args.today)
    try:
        DatabaseSession.initialize()
    except (DatabaseUrlError, LedgerInPublicSchemaError) as exc:
        _log_cli_error(f"Cannot seed demo database.\n\n{exc}")
        return 1
    except Exception:  # noqa: BLE001 - the driver's text names the host and the user
        _log_cli_error("Cannot seed demo database: the ledger could not be opened.")
        return 1
    try:
        try:
            Container().get_key_ring(env_key_only=True)  # never a key file beside a server ledger
        except KeyConfigurationError as exc:
            _log_cli_error(f"Cannot seed demo database.\n\n{exc}")
            return 1
        if not _server_ledger_is_empty(DatabaseSession.get_session):
            _log_cli_error(SERVER_LEDGER_NOT_EMPTY.format(env=config.DATABASE_URL_ENV))
            return 1
        # C2 review S5: bring the (empty) ledger to head, with RLS on, before the service starts,
        # so a seeded ledger never reads as "pending from base". Nothing to back up: it is empty.
        try:
            Container().upgrade_ledger()
        except Exception:  # noqa: BLE001 - the text can name the host and the user
            _log_cli_error("Cannot seed demo database: the ledger could not be upgraded.")
            return 1
        count = seed_demo_book(DatabaseSession.get_session, today=today)
        _log_cli(
            logging.INFO,
            f"Seeded {count} demo securities into the {config.DATABASE_URL_ENV} database",
        )
        return 0
    finally:
        engine = DatabaseSession.get_engine()
        if engine is not None:
            engine.dispose()


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m finhive_app.infrastructure.seed",
        description=(
            "Seed a demo SQLite database with synthetic security data. "
            "Never runs against the live database -- see assert_seed_target."
        ),
    )
    parser.add_argument(
        "--db",
        default=None,
        help=(
            "Path to the demo database file to create (or replace). Leave it out when "
            f"{config.DATABASE_URL_ENV} is set: the demo data then goes into that server database."
        ),
    )
    parser.add_argument(
        "--today",
        default=FIXTURE_TODAY.isoformat(),
        help=(
            "Pinned 'today' for status computation, YYYY-MM-DD "
            f"(default {FIXTURE_TODAY.isoformat()})."
        ),
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Overwrite --db (and its -wal/-shm sidecars) if it already exists and is non-empty.",
    )
    args = parser.parse_args(argv)

    # An explicit --db is the file seeder of old, whatever the environment says. No --db: the
    # server ledger when FINHIVE_DATABASE_URL is set, else an error.
    if args.db is None:
        if config.database_url_setting() is None:
            parser.error(f"--db is required (or set {config.DATABASE_URL_ENV})")
        return _seed_server_ledger(args)

    db_path = Path(args.db).expanduser().resolve()
    today = date.fromisoformat(args.today)

    # A demo ledger keeps its accounts beside itself. In the data folder those would be the real
    # accounts, and the demo's owner would block the real ledger's first start (review S3).
    if db_path.is_relative_to(config.DATA_DIR.resolve()):
        _log_cli_error(
            "Refusing to seed: the demo ledger may not be inside FinHive's data folder. "
            "Choose a folder of its own."
        )
        return 1
    # `--replace` is for demo ledgers only, whatever path it is given (review S4).
    in_use = args.replace and db_path.exists() and db_path.stat().st_size > 0
    demo = in_use and is_demo_file(db_path)

    # Prove the master key is usable, and BEFORE `assert_seed_target` can
    # delete anything -- `--replace` unlinks an existing non-empty target's
    # file and `-wal`/`-shm` sidecars as part of that check (KCH-231 review
    # 1, item 4): if the key turned out to be unusable, that deletion must
    # not have already happened. Same reasoning as main.py step 3a: a seed
    # encrypted under a key that turns out to be unusable is worse than no
    # file at all -- here that also means it must be worse than losing
    # whatever `--replace` was about to overwrite.
    # F-006: with no key configured, this is where a first-time demo run
    # creates the key file. The target counts as a database to protect unless
    # `--replace` is about to recreate it: a kept demo ledger encrypted under
    # a key that is now gone must not get a new key quietly minted beside it.
    container = Container()
    try:
        container.get_key_ring(also_protect=() if demo else (db_path,), server_ledger=False)
    except KeyConfigurationError as exc:
        _log_cli_error(f"Cannot seed demo database.\n\n{exc}")
        return 1

    # demo-reset keeps who may do what (Q208): read it before the old file goes.
    kept: list[dict] = []

    def before_delete() -> None:
        if not demo:
            raise SeedRefused(
                f"{db_path} is not a demo ledger, so it is left as it is. If it is an old demo, "
                "delete the file yourself and run this again."
            )
        try:
            kept.extend(read_memberships(db_path))
        except MembershipsUnreadable:  # review S5: a reseed without them locks everyone out
            raise SeedRefused(
                f"the members of {db_path} could not be read, so it is left as it is. To start "
                "over, delete the file and the auth folder beside it, then run this again."
            ) from None

    try:
        assert_seed_target(db_path, replace=args.replace, before_delete=before_delete)
    except SeedRefused as exc:
        _log_cli_error(f"Refusing to seed: {exc}")
        return 1

    engine = create_sqlite_engine(db_path)
    try:
        Base.metadata.create_all(engine)
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        count = seed_demo_book(session_factory, today=today)
        write_memberships(session_factory, kept)
        _log_cli(logging.INFO, f"Seeded {count} demo securities into {db_path}")
    finally:
        engine.dispose()

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
