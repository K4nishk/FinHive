"""Wave 3, lane W-P: `GET` and `PUT /api/me/preferences` (API-12, R9) and
`POST /api/admin/statuses/recompute` (R3.7, R10.3).

The real Container on a throwaway ledger seeded with the demo securities, driven through TestClient.
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.container import Container
from finhive_app.domain.value_objects.status import SecurityStatus
from finhive_app.infrastructure.database.models import SecurityModel, UserPreferencesModel
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.repositories import sqlalchemy_security_repo
from finhive_app.infrastructure.seed import demo_seed
from finhive_app.infrastructure.seed.demo_fixture import DEMO_SECURITIES, FIXTURE_TODAY
from sqlalchemy import event

EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
URL = "/api/me/preferences"
RECOMPUTE = "/api/admin/statuses/recompute"
RED = {"background": "#ff0000", "text": "#ffffff", "bold": True}
BODY = {"theme": "light", "status_colours": {"Overdue": RED}}


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()  # the key before the first row, as in the app
    demo_seed.seed(DatabaseSession.get_session, today=FIXTURE_TODAY)
    container.clock = FixedClock(FIXTURE_TODAY)
    provider = container.identity_provider()
    passwords = {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        uid = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(uid, "org-1", "Org", role, True))
    client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s = SimpleNamespace(container=container, client=client)
    s.auth = lambda role: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    yield s
    container.shutdown()


def put(stack, role, body, version):
    headers = {**stack.auth(role)}
    if version is not None:
        headers["If-Match"] = f'"v{version}"'
    return stack.client.put(URL, json=body, headers=headers)


# ---- reading -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
def test_a_person_with_no_row_reads_the_desktops_defaults_at_version_0(stack, role):
    got = stack.client.get(URL, headers=stack.auth(role))
    assert got.status_code == 200
    assert got.json() == {"theme": "dark", "status_colours": {}, "row_version": 0}
    assert got.headers["etag"] == '"v0"'


def test_reading_needs_a_sign_in(stack):
    got = stack.client.get(URL)
    assert got.status_code == 401 and got.json()["code"] == "invalid_token"


def test_writing_needs_a_sign_in_and_that_is_asked_before_the_if_match(stack):
    with_tag = stack.client.put(URL, json=BODY, headers={"If-Match": '"v0"'})
    without_tag = stack.client.put(URL, json=BODY)
    assert with_tag.status_code == 401 and without_tag.status_code == 401


# ---- writing -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
def test_every_role_saves_its_own_first_row_with_version_0_and_reads_it_back(stack, role):
    saved = put(stack, role, BODY, 0)
    assert saved.status_code == 200
    assert saved.json() == {
        "theme": "light",
        "status_colours": {"Overdue": RED},
        "row_version": 1,
    }
    assert saved.headers["etag"] == '"v1"'
    got = stack.client.get(URL, headers=stack.auth(role))
    assert got.json() == saved.json() and got.headers["etag"] == '"v1"'


def test_a_save_that_names_the_current_version_moves_it_by_one(stack):
    put(stack, Role.OWNER, BODY, 0)
    second = put(stack, Role.OWNER, {"theme": "dark", "status_colours": {}}, 1)
    assert second.status_code == 200
    assert second.json() == {"theme": "dark", "status_colours": {}, "row_version": 2}
    assert second.headers["etag"] == '"v2"'


def test_the_text_sizes_are_kept_and_need_no_theme(stack):
    body = {"theme": None, "status_colours": {}, "value_size": "largest", "heading_size": "small"}
    saved = put(stack, Role.VIEWER, body, 0)
    assert saved.status_code == 200
    got = stack.client.get(URL, headers=stack.auth(Role.VIEWER)).json()
    assert got == {
        "status_colours": {},
        "value_size": "largest",
        "heading_size": "small",
        "row_version": 1,
    }
    assert "value_size" not in stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()
    assert put(stack, Role.VIEWER, {**body, "value_size": "99px"}, 1).status_code == 422


def test_a_save_replaces_the_whole_row(stack):
    put(stack, Role.OWNER, {"theme": "light", "status_colours": {"Overdue": RED}}, 0)
    put(stack, Role.OWNER, {"theme": "dark", "status_colours": {"Active": RED}}, 1)
    got = stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()
    assert got["status_colours"] == {"Active": RED}


def test_a_stale_version_is_409_with_the_current_version_and_nothing_stored_changes(stack):
    put(stack, Role.OWNER, BODY, 0)
    put(stack, Role.OWNER, {"theme": "dark", "status_colours": {}}, 1)  # now at 2
    stale = put(stack, Role.OWNER, {"theme": "light", "status_colours": {"Active": RED}}, 1)
    assert stale.status_code == 409
    body = stale.json()
    assert body["code"] == "edit_conflict" and body["current_version"] == 2
    assert "light" not in json.dumps(body) and "#ff0000" not in json.dumps(body)
    kept = stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()
    assert kept == {"theme": "dark", "status_colours": {}, "row_version": 2}


def test_a_first_save_naming_version_0_is_refused_once_a_row_exists(stack):
    put(stack, Role.OWNER, BODY, 0)
    again = put(stack, Role.OWNER, {"theme": "dark", "status_colours": {}}, 0)
    assert again.status_code == 409 and again.json()["current_version"] == 1


def test_a_save_naming_a_version_for_a_row_that_does_not_exist_is_409_at_version_0(stack):
    got = put(stack, Role.OWNER, BODY, 5)
    assert got.status_code == 409 and got.json()["current_version"] == 0
    assert stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()["row_version"] == 0


def test_a_save_without_if_match_is_428_and_stores_nothing(stack):
    got = put(stack, Role.OWNER, BODY, None)
    assert got.status_code == 428 and got.json()["code"] == "if_match_required"
    assert stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()["row_version"] == 0


def test_two_first_saves_that_race_leave_the_loser_a_409_with_the_winners_version(stack):
    from finhive_app.application.errors import StaleVersionError
    from finhive_app.infrastructure.repositories.sqlalchemy_preferences_repo import (
        SqlAlchemyPreferencesStore,
    )

    store = SqlAlchemyPreferencesStore(DatabaseSession.get_session)
    store.save("racer", "dark", {}, 0)  # the winner

    def loser_session():
        session = DatabaseSession.get_session()
        real_get, looked = session.get, []

        def get(model, key, *a, **kw):
            if not looked:  # the loser looked before the winner committed
                looked.append(1)
                return None
            return real_get(model, key, *a, **kw)

        session.get = get
        return session

    with pytest.raises(StaleVersionError) as raised:
        SqlAlchemyPreferencesStore(loser_session).save("racer", "light", {}, 0)
    assert raised.value.current_version == 1
    assert store.get("racer").theme == "dark"


# ---- each role has its own row -----------------------------------------------------------


def test_one_persons_save_never_shows_in_another_persons_row(stack):
    put(stack, Role.OWNER, BODY, 0)
    other = stack.client.get(URL, headers=stack.auth(Role.VIEWER))
    assert other.json() == {"theme": "dark", "status_colours": {}, "row_version": 0}
    # and the viewer's own first save does not collide with the owner's version
    theirs = put(stack, Role.VIEWER, {"theme": "dark", "status_colours": {"Paidoff": RED}}, 0)
    assert theirs.status_code == 200 and theirs.json()["row_version"] == 1
    assert stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()["theme"] == "light"


def test_the_row_is_keyed_by_the_signed_in_user_id_and_a_body_cannot_name_another(stack):
    uid = stack.container.identity_provider().verify(
        stack.auth(Role.BOOKKEEPER)["Authorization"][7:]
    ).user_id
    put(stack, Role.BOOKKEEPER, BODY, 0)
    session = DatabaseSession.get_session()
    try:
        keys = [r.user_id for r in session.query(UserPreferencesModel).all()]
    finally:
        session.close()
    assert keys == [uid]
    sneaky = put(stack, Role.VIEWER, {**BODY, "user_id": uid}, 0)
    assert sneaky.status_code == 422


# ---- validation --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"theme": "blue", "status_colours": {}},
        {"status_colours": {}},
        {"theme": "dark", "status_colours": {"Bogus": RED}},
        {"theme": "dark", "status_colours": {"Active": {**RED, "background": "red"}}},
        {"theme": "dark", "status_colours": {"Active": {**RED, "text": "#fff"}}},
        {"theme": "dark", "status_colours": {"Active": {**RED, "background": "url(x)"}}},
        {"theme": "dark", "status_colours": {"Active": {"background": "#ff0000"}}},
        {"theme": "dark", "status_colours": {"Active": {**RED, "extra": 1}}},
    ],
)
def test_a_bad_body_is_422_and_stores_nothing(stack, body):
    got = put(stack, Role.OWNER, body, 0)
    assert got.status_code == 422
    assert stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()["row_version"] == 0


def test_a_colour_is_stored_in_lower_case(stack):
    body = {"theme": "dark", "status_colours": {"Active": {**RED, "background": "#AABBCC"}}}
    got = put(stack, Role.OWNER, body, 0)
    assert got.json()["status_colours"]["Active"]["background"] == "#aabbcc"


# ---- the status recompute ----------------------------------------------------------------


def _statuses():
    session = DatabaseSession.get_session()
    try:
        return {r.reference_id: r.status for r in session.query(SecurityModel).all()}
    finally:
        session.close()


@pytest.mark.parametrize("role", [Role.BOOKKEEPER, Role.VIEWER])
def test_only_the_owner_may_recompute(stack, role):
    got = stack.client.post(RECOMPUTE, headers=stack.auth(role))
    assert got.status_code == 403 and got.json()["code"] == "forbidden"


def test_recompute_needs_a_sign_in(stack):
    assert stack.client.post(RECOMPUTE).status_code == 401


def test_the_owners_recompute_changes_stale_statuses_and_says_how_many(stack):
    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    before = _statuses()
    got = stack.client.post(RECOMPUTE, headers=stack.auth(Role.OWNER))
    assert got.status_code == 200
    after = _statuses()
    moved = [ref for ref in before if before[ref] != after[ref]]
    assert len(moved) >= 3, "the demo ledger must have several securities that change"
    assert got.json() == {"changed": len(moved)}
    assert all(after[ref] == SecurityStatus.OVERDUE.value for ref in moved)


def test_the_answer_is_a_count_and_never_a_name_or_an_amount(stack):
    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    got = stack.client.post(RECOMPUTE, headers=stack.auth(Role.OWNER))
    assert set(got.json()) == {"changed"}
    text = got.text
    for security in DEMO_SECURITIES:
        assert security.borrower_name not in text and security.ref not in text
        assert str(security.amount) not in text


def test_recompute_is_idempotent(stack):
    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    first = stack.client.post(RECOMPUTE, headers=stack.auth(Role.OWNER)).json()["changed"]
    assert first > 0
    settled = _statuses()
    second = stack.client.post(RECOMPUTE, headers=stack.auth(Role.OWNER))
    assert second.json() == {"changed": 0}
    assert _statuses() == settled


def _count_statements(fn):
    engine = DatabaseSession.get_engine()
    seen: list[str] = []

    def spy(conn, cursor, statement, params, context, executemany):
        verb = statement.lstrip().split(None, 1)[0].upper()
        # Taking the ledger's write lock reads and writes no row: BEGIN IMMEDIATE on SQLite,
        # lock_timeout and the advisory lock on PostgreSQL.
        lock = verb == "BEGIN" or "set_config" in statement or "pg_advisory" in statement
        if not lock:
            seen.append(verb)

    event.listen(engine, "before_cursor_execute", spy)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    return seen


def test_the_recompute_is_one_select_and_one_update_however_many_securities_change(stack):
    """R10.3: one bulk update. (Before this lane it was one UPDATE for each security.)"""
    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    before = _statuses()
    headers = stack.auth(Role.OWNER)  # sign-in work happens outside the counted call
    seen = _count_statements(lambda: stack.client.post(RECOMPUTE, headers=headers))
    changed = sum(1 for ref, status in _statuses().items() if before[ref] != status)
    assert changed >= 3
    assert seen.count("UPDATE") == 1
    # the route's statements: the sign-in's membership lookup, the active securities, ONE update,
    # then the active deposits (Q209: a second list; none here, so no second update)
    assert seen == ["SELECT", "SELECT", "UPDATE", "SELECT"]


def test_the_use_case_alone_is_exactly_one_select_and_one_update(stack):
    from finhive_app.application.use_cases.securities.recompute_statuses import (
        RecomputeAllStatuses,
    )

    clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    use_case = RecomputeAllStatuses(stack.container.get_uow, clock=clock)
    seen = _count_statements(use_case.execute)
    assert seen == ["SELECT", "UPDATE", "SELECT"]  # securities (read, write), then deposits (read)


def test_a_recompute_that_changes_nothing_writes_nothing(stack):
    headers = stack.auth(Role.OWNER)
    stack.client.post(RECOMPUTE, headers=headers)  # settle
    seen = _count_statements(lambda: stack.client.post(RECOMPUTE, headers=headers))
    assert "UPDATE" not in seen


def test_a_long_list_is_cut_into_chunks_and_each_chunk_is_one_update(stack, monkeypatch):
    monkeypatch.setattr(sqlalchemy_security_repo, "_BULK_STATUS_CHUNK", 2)
    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    before = _statuses()
    headers = stack.auth(Role.OWNER)
    seen = _count_statements(lambda: stack.client.post(RECOMPUTE, headers=headers))
    changed = sum(1 for ref, status in _statuses().items() if before[ref] != status)
    assert seen.count("UPDATE") == -(-changed // 2)  # ceil(changed / 2)


def test_a_reference_named_twice_keeps_the_last_status(stack):
    refs = sorted(_statuses())[:1]
    uow = stack.container.get_uow()
    with uow:
        uow.securities.bulk_update_status(
            [(refs[0], SecurityStatus.PENDING), (refs[0], SecurityStatus.OVERDUE)]
        )
        uow.commit()
    assert _statuses()[refs[0]] == SecurityStatus.OVERDUE.value


def test_a_status_change_raises_the_securities_row_version_by_one(stack):
    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    session = DatabaseSession.get_session()
    try:
        before = {r.reference_id: (r.status, r.row_version) for r in session.query(SecurityModel)}
    finally:
        session.close()
    stack.client.post(RECOMPUTE, headers=stack.auth(Role.OWNER))
    session = DatabaseSession.get_session()
    try:
        after = {r.reference_id: (r.status, r.row_version) for r in session.query(SecurityModel)}
    finally:
        session.close()
    for ref, (status, version) in before.items():
        new_status, new_version = after[ref]
        assert new_version == version + (1 if new_status != status else 0)


# ---- parity and the server log -----------------------------------------------------------


def test_the_http_recompute_says_what_the_use_case_alone_changes(stack):
    """Parity: the route answers the use case's own count, no more and no less."""
    from finhive_app.application.use_cases.securities.recompute_statuses import (
        RecomputeAllStatuses,
    )

    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    before = _statuses()
    expected = RecomputeAllStatuses(stack.container.get_uow, clock=stack.container.clock).execute()
    session = DatabaseSession.get_session()
    try:  # put every security back to how it was, so the route faces the same stale ledger
        for ref, status in before.items():
            rows = session.query(SecurityModel).filter(SecurityModel.reference_id == ref)
            rows.update({"status": status})
        session.commit()
    finally:
        session.close()
    got = stack.client.post(RECOMPUTE, headers=stack.auth(Role.OWNER))
    assert expected > 0 and got.json() == {"changed": expected}


def test_the_http_preferences_match_the_use_cases(stack):
    from finhive_app.application.use_cases.preferences.preferences import (
        GetMyPreferences,
        ReplaceMyPreferences,
    )

    store = stack.container.preferences_store()
    who = stack.client.get("/api/me", headers=stack.auth(Role.OWNER)).json()
    user_id = who.get("user_id") or who.get("id")
    saved = ReplaceMyPreferences(store).execute(user_id, "light", {"Overdue": RED}, 0)
    got = stack.client.get(URL, headers=stack.auth(Role.OWNER)).json()
    assert (got["theme"], got["row_version"]) == (saved.theme, saved.row_version)
    assert got["status_colours"] == {"Overdue": RED}
    assert GetMyPreferences(store).execute(user_id).row_version == got["row_version"]


def test_the_server_log_holds_no_name_group_amount_or_colour(stack, caplog):
    stack.container.clock = FixedClock(FIXTURE_TODAY + timedelta(days=400))
    with caplog.at_level(logging.DEBUG):
        stack.client.post(RECOMPUTE, headers=stack.auth(Role.OWNER))
        stack.client.post(RECOMPUTE, headers=stack.auth(Role.VIEWER))
        put(stack, Role.OWNER, BODY, 0)
        put(stack, Role.OWNER, {"theme": "light", "status_colours": {"Overdue": "x"}}, 1)
        put(stack, Role.OWNER, BODY, 0)  # stale
        stack.client.get(URL, headers=stack.auth(Role.OWNER))
    secrets_ = {v for d in DEMO_SECURITIES for v in (d.borrower_name, d.borrower_group, d.ref)}
    secrets_ |= {str(d.amount) for d in DEMO_SECURITIES} | {"#ff0000"}
    log = caplog.text.lower()
    assert [s for s in secrets_ if s and str(s).lower() in log] == []
