"""memberships table, Alembic migration, repository and seed command."""

from __future__ import annotations

import secrets

import pytest
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.infrastructure.alembic_migrations import downgrade_to, upgrade_to_head
from finhive_app.infrastructure.auth import seed as seed_module
from finhive_app.infrastructure.auth.local_provider import LocalIdentityProvider
from finhive_app.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository
from finhive_app.infrastructure.database.session import create_sqlite_engine
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

OLD_COLUMNS = "user_id, org_id, org_name, role, active, created_at, updated_at"


@pytest.fixture
def engine(tmp_path):
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    yield engine
    engine.dispose()  # the pooled connection is closed here, not left to the collector (3.13)


@pytest.fixture
def repo(engine):
    upgrade_to_head(engine)
    return SqlAlchemyMembershipRepository(sessionmaker(bind=engine, expire_on_commit=False))


def test_migration_creates_the_columns_and_is_reversible(engine):
    upgrade_to_head(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("memberships")}
    assert cols == {
        "user_id", "org_id", "org_name", "role", "active", "created_at", "updated_at",
        "must_change_password", "signed_in_after",
    }
    downgrade_to(engine, "base")
    assert "memberships" not in inspect(engine).get_table_names()


def test_migration_is_safe_after_create_all_and_when_rerun(engine):
    from finhive_app.infrastructure.auth.models import MembershipModel

    MembershipModel.__table__.create(engine)
    upgrade_to_head(engine)
    upgrade_to_head(engine)
    assert "memberships" in inspect(engine).get_table_names()


def test_database_refuses_an_unknown_role(repo, engine):
    sql = text(
        f"INSERT INTO memberships ({OLD_COLUMNS}) "  # noqa: S608 - a constant
        "VALUES ('u', 'o', 'n', 'superuser', 1, '2026-01-01', '2026-01-01')"
    )
    with pytest.raises(IntegrityError), engine.begin() as c:
        c.execute(sql)


def test_add_then_for_user_round_trips(repo):
    repo.add(Membership("u1", "o1", "Org", Role.BOOKKEEPER, True))
    assert repo.for_user("u1") == Membership("u1", "o1", "Org", Role.BOOKKEEPER, True)
    assert repo.for_user("nobody") is None


def test_the_temporary_password_flag_and_the_sign_out_time_are_kept_and_set(repo):
    given = Membership("u1", "o1", "Org", Role.VIEWER, must_change_password=True)
    repo.add(given)
    assert repo.for_user("u1") == given
    repo.set_must_change("u1", "o1", False)
    repo.set_signed_in_after("u1", "o1", 4_102_444_800)
    changed = repo.members_of("o1")[0]
    assert changed.must_change_password is False and changed.signed_in_after == 4_102_444_800
    repo.set_signed_in_after("u1", "o1", None)
    assert repo.for_user("u1").signed_in_after is None
    with pytest.raises(LookupError):
        repo.set_must_change("u1", "other", True)
    with pytest.raises(LookupError):
        repo.set_signed_in_after("u1", "other", 1)


def test_the_members_of_a_ledger_from_before_0022_can_be_carried_over(tmp_path, repo, engine):
    from finhive_app.infrastructure.auth.accounts_home import read_memberships, write_memberships

    repo.add(Membership("u1", "o1", "Org", Role.OWNER))
    downgrade_to(engine, "0021_pan_event_names")
    kept = read_memberships(tmp_path / "ledger.db")
    assert [row["user_id"] for row in kept] == ["u1"]
    repo2 = create_sqlite_engine(tmp_path / "second.db")
    try:
        upgrade_to_head(repo2)
        sessions = sessionmaker(bind=repo2, expire_on_commit=False)
        write_memberships(sessions, kept)
        carried = SqlAlchemyMembershipRepository(sessions).for_user("u1")
        assert carried == Membership("u1", "o1", "Org", Role.OWNER)
    finally:
        repo2.dispose()


def test_a_second_membership_for_one_user_is_refused(repo):
    repo.add(Membership("u1", "o1", "One", Role.VIEWER, True))
    with pytest.raises(ValueError):
        repo.add(Membership("u1", "o2", "Two", Role.OWNER, True))
    assert repo.for_user("u1").org_id == "o1"


def test_a_user_with_two_rows_gets_no_membership_not_a_pick(repo, engine):
    """Rows added around the repository must not let an active row elsewhere win."""
    repo.add(Membership("u1", "o1", "One", Role.VIEWER, False))
    with engine.begin() as c:
        c.execute(
            text(
                f"INSERT INTO memberships ({OLD_COLUMNS}) VALUES "  # noqa: S608
                "('u1', 'o2', 'Two', 'owner', 1, '2026-01-01', '2026-01-01')"
            )
        )
    assert repo.for_user("u1") is None


def test_set_role_updates_and_unknown_membership_raises(repo):
    repo.add(Membership("u1", "o1", "Org", Role.VIEWER, True))
    repo.set_role("u1", "o1", Role.OWNER)
    assert repo.for_user("u1").role is Role.OWNER
    with pytest.raises(LookupError):
        repo.set_role("u1", "other", Role.OWNER)


def test_add_refuses_a_duplicate(repo):
    repo.add(Membership("u1", "o1", "Org", Role.VIEWER, True))
    with pytest.raises(ValueError):
        repo.add(Membership("u1", "o1", "Org", Role.OWNER, True))


def test_seed_creates_three_accounts_and_memberships_and_is_idempotent(tmp_path, repo):
    provider = LocalIdentityProvider(tmp_path / "auth", repo._session_factory)
    passwords = iter(p for _ in range(3) for p in [secrets.token_urlsafe(16)] * 2)
    out: list[str] = []
    created = seed_module.seed(provider, repo, lambda _p: next(passwords), out=out.append)
    assert len(created) == 3
    roles = {repo.for_user(provider.user_id_for(e)).role for e in created}
    assert roles == {Role.OWNER, Role.BOOKKEEPER, Role.VIEWER}
    assert seed_module.seed(provider, repo, lambda _p: pytest.fail("asked"), out=out.append) == []


def test_seed_asks_again_for_short_or_mismatched_passwords(tmp_path, repo):
    provider = LocalIdentityProvider(tmp_path / "auth", repo._session_factory)
    good = secrets.token_urlsafe(16)
    answers = iter(["short", good, "different-one-xx", good, good] + [good] * 10)
    # one account only: pre-create the other two
    for _role, email in seed_module.ACCOUNTS[1:]:
        provider.add_account(email, good)
    out: list[str] = []
    seed_module.seed(provider, repo, lambda _p: next(answers), out=out.append)
    assert any("at least" in line for line in out) and any("did not match" in line for line in out)


def test_seed_main_uses_the_configured_ledger(tmp_path, monkeypatch):
    from finhive_app import config

    answers = iter(p for _ in range(3) for p in [secrets.token_urlsafe(16)] * 2)
    monkeypatch.setattr(seed_module.getpass, "getpass", lambda _p: next(answers))
    assert seed_module.main(["--org-name", "Test Org"]) == 0
    assert (config.DATA_DIR / "auth" / "accounts.json").exists()
    assert config.DB_PATH.exists()


def test_reseeding_against_a_second_ledger_adds_the_missing_memberships(tmp_path, repo, request):
    provider = LocalIdentityProvider(tmp_path / "auth", repo._session_factory)
    pw = iter(p for _ in range(3) for p in [secrets.token_urlsafe(16)] * 2)
    seed_module.seed(provider, repo, lambda _p: next(pw), out=lambda _l: None)
    second = create_sqlite_engine(tmp_path / "second.db")
    request.addfinalizer(second.dispose)
    upgrade_to_head(second)
    repo2 = SqlAlchemyMembershipRepository(sessionmaker(bind=second, expire_on_commit=False))
    out: list[str] = []
    seed_module.seed(provider, repo2, lambda _p: pytest.fail("asked"), out=out.append)
    for _role, email in seed_module.ACCOUNTS:
        assert repo2.for_user(provider.user_id_for(email)) is not None
    assert any("membership added" in line for line in out)


def test_migration_0002_creates_refresh_tokens_and_reverses(engine):
    upgrade_to_head(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("refresh_tokens")}
    assert cols == {"token_hash", "user_id", "expires_at", "used_at"}
    downgrade_to(engine, "0001_memberships")
    names = inspect(engine).get_table_names()
    assert "refresh_tokens" not in names and "memberships" in names


def test_migration_0002_is_safe_after_create_all_and_when_rerun(engine):
    from finhive_app.infrastructure.auth.models import RefreshTokenModel

    RefreshTokenModel.__table__.create(engine)
    upgrade_to_head(engine)
    upgrade_to_head(engine)
    assert "refresh_tokens" in inspect(engine).get_table_names()
