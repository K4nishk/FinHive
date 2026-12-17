"""Lane H-FIX1, slice 3 (H1 threat model T9): no API docs in hosted mode."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app

PATHS = ("/api/docs", "/api/openapi.json")


@pytest.fixture
def make_app(monkeypatch):
    def build(hosted: bool, **kwargs) -> TestClient:
        monkeypatch.delenv(config.HOSTED_ENV, raising=False)
        if hosted:
            monkeypatch.setenv(config.HOSTED_ENV, "1")
            # the hosted Host guard (review B1) answers only listed hosts; TestClient's is this one
            monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
        return TestClient(create_app(**kwargs))

    return build


@pytest.mark.parametrize("path", PATHS)
def test_hosted_mode_answers_404_for_the_docs_and_the_openapi_document(make_app, path):
    assert make_app(True).get(path).status_code == 404


@pytest.mark.parametrize("path", PATHS)
def test_outside_hosted_mode_both_still_answer(make_app, path):
    assert make_app(False).get(path).status_code == 200


def test_hosted_mode_wins_over_an_explicit_docs_true(make_app):
    client = make_app(True, docs=True)
    assert [client.get(p).status_code for p in PATHS] == [404, 404]


def test_the_docs_switch_still_turns_them_off_outside_hosted_mode(make_app):
    client = make_app(False, docs=False)
    assert [client.get(p).status_code for p in PATHS] == [404, 404]
