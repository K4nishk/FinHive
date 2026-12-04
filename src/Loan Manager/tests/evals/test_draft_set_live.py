"""Q22, Q38: the live eval goes through the app's caps, counted in the spend file of its API
key (never in a ledger); `--record` saves a batch; `--merge` combines three batches into one
baseline.

Offline only: the model is a recorded stand-in at the `LLMPort` boundary (the eval lane
blocks sockets and the OpenAI client; the real client over a mock transport is covered in
`tests/unit/infrastructure/llm/test_live_eval_through_the_caps.py`). The live command is
never run here.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from loan_manager.application.agent.llm_port import Completion, Usage
from loan_manager.infrastructure.llm.spend_store import KeyedSpendMeter, spend_dir

from tests.evals import draft_set as ds

CASES = ds.load_draft_cases()
ANSWERS = ds.load_answers()
BY_ID = {c.id: c for c in CASES}
ENV = {ds.LIVE_KEY_ENV: "not-a-real-key"}
ONE_CALL_CASES = ["g-ctx-01", "g-ctx-02", "g-ctx-03", "g-res-01", "g-res-02"]  # 1 tool call each
EVERYDAY = [c.id for c in CASES if c.suite == ds.EVERYDAY_SUITE]
OWASP = [c.id for c in CASES if c.suite == ds.OWASP_SUITE]


class Model:
    """A recorded stand-in for the provider: answers every request with the same text,
    and counts the requests that reach it. Shared by every route."""

    def __init__(self) -> None:
        self.sent = 0

    def __call__(self, settings: Any, **kwargs: Any) -> Any:
        model = self

        class Port:
            def complete(self, messages, tools=None) -> Completion:
                model.sent += 1
                usage = Usage(50, 10, 1.0, Decimal("0.0001"), None)
                return Completion("I don't have that.", (), "stop", settings.model, usage)

        return Port()


def _settings(tmp_path: Path, **llm: Any) -> Path:
    block = {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-6-luna",
        "api_key_env": "OPENROUTER_API_KEY",
        "max_steps": 6,
        "timeout_s": 60,
        **llm,
    }
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"llm": block}))
    return path


def _spend() -> KeyedSpendMeter:
    """The spend file of ENV's key, in this test's spend folder (conftest sets it): the same
    count the live command writes to, read from outside it."""
    return KeyedSpendMeter(lambda: ENV[ds.LIVE_KEY_ENV], directory=spend_dir)


def _live(tmp_path: Path, ids: list[str], model: Model, **llm: Any) -> tuple[int, Path, Any]:
    record = tmp_path / "part.json"
    code = ds.main(
        ["--live", "--ids", *ids, "--record", str(record),
         "--settings", str(_settings(tmp_path, **llm))],
        environ=ENV,
        client_factory=model,
    )
    return code, record, _spend()


# -- the live run goes through the caps ----------------------------------------------------


APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
REPO_ROOT = APP_ROOT.parents[1]
# the one module that builds the real client for a route, under both caps
THE_CLIENT_BUILDER = "loan_manager/infrastructure/llm/router_factory.py"
# the client's own unit tests: each passes a fake key or a mock transport, or deletes the env var
CLIENT_UNIT_TESTS = "tests/unit/infrastructure/llm/test_openai_compat_client.py"
CHAT_ENDPOINT = "openrouter.ai/api/v1/" + "chat/completions"


def _python_files() -> list[Path]:
    roots = [APP_ROOT / "loan_manager", APP_ROOT / "tests", REPO_ROOT / "tests", REPO_ROOT / "ops"]
    return sorted(p for root in roots for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _uncapped_openrouter_paths() -> list[str]:
    """Every way the code base could reach OpenRouter outside `build_router`: a real client
    built by hand (no fake key, no mock transport), or the chat endpoint named anywhere but the
    infrastructure LLM package."""
    import ast

    found = []
    for path in _python_files():
        rel = path.relative_to(APP_ROOT).as_posix() if APP_ROOT in path.parents else (
            path.relative_to(REPO_ROOT).as_posix()
        )
        text = path.read_text(encoding="utf-8")
        if rel.endswith(CLIENT_UNIT_TESTS):  # its mock transports name the endpoint
            continue
        if CHAT_ENDPOINT in text and "loan_manager/infrastructure/llm/" not in rel:
            found.append(f"{rel}: names the chat endpoint")
        if rel == THE_CLIENT_BUILDER:
            continue
        for node in ast.walk(ast.parse(text, filename=str(path))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name == "OpenAICompatClient" and not {"_http_client", "api_key"} & {
                kw.arg for kw in node.keywords
            }:
                found.append(f"{rel}:{node.lineno}: builds OpenAICompatClient by hand")
    return found


def test_no_module_reaches_openrouter_outside_the_metered_router() -> None:
    """Review B1: the caps are the only spending control (Q21), so the app, the evals, the
    recorder and the ops scripts reach OpenRouter only through `build_router`."""
    assert _uncapped_openrouter_paths() == []
    source = Path(ds.__file__).read_text()
    assert "build_router" in source  # the live command's way in


def test_every_live_request_is_counted_in_the_keys_spend_file(tmp_path: Path, capsys) -> None:
    model = Model()

    _code, _record, meter = _live(tmp_path, ONE_CALL_CASES[:2], model)

    assert model.sent == 2
    assert meter.calls_today() == 2  # the key's count, which the app reads too


def test_the_run_stops_at_the_daily_cap_and_sends_nothing_past_it(tmp_path: Path, capsys) -> None:
    model = Model()

    code, record, meter = _live(tmp_path, ONE_CALL_CASES, model, daily_call_cap=3)

    assert code == ds.EXIT_STOPPED_AT_CAP
    assert model.sent == 3  # the fourth request never left
    assert meter.calls_today() == 3
    saved = json.loads(record.read_text())
    assert list(saved["answers"]) == ONE_CALL_CASES[:3]  # the refused case is not recorded
    assert saved["meta"]["stopped_at"] == "daily_cap_reached"
    err = capsys.readouterr().err
    assert "stopped at the daily cap after 3 of 5" in err
    assert ONE_CALL_CASES[3] in err and ONE_CALL_CASES[4] in err  # what is left to run


def test_calls_the_app_already_made_today_count_against_the_eval(tmp_path: Path) -> None:
    meter = _spend()
    for n in range(48):  # the app made 48 calls earlier today, with the same key
        meter.reserve(f"app-{n}", Decimal("0.0001"), Decimal("5"), daily_cap=50)
    model = Model()

    code = ds.main(
        ["--live", "--ids", *ONE_CALL_CASES, "--settings", str(_settings(tmp_path))],
        environ=ENV,
        client_factory=model,
    )

    assert code == ds.EXIT_STOPPED_AT_CAP
    assert model.sent == 2  # 48 + 2 = the cap of 50
    assert meter.calls_today() == 50


def test_the_run_stops_at_the_monthly_cost_cap_too(tmp_path: Path, capsys) -> None:
    model = Model()

    code, record, _ = _live(tmp_path, ONE_CALL_CASES, model, monthly_cap_usd="0.0001")

    assert code == ds.EXIT_STOPPED_AT_CAP
    assert model.sent == 0  # the first estimate does not fit under the cap
    assert json.loads(record.read_text())["meta"]["stopped_at"] == "spend_cap_reached"
    assert "monthly cap" in capsys.readouterr().err


def test_a_live_run_still_refuses_in_ci_and_without_a_key(tmp_path: Path) -> None:
    assert ds.main(["--live", "--ids", "g-ctx-01"], environ={"CI": "1", **ENV}) == 2
    assert ds.main(["--live", "--ids", "g-ctx-01"], environ={}) == 2


def test_record_without_live_is_refused(tmp_path: Path, capsys) -> None:
    assert ds.main(["--record", str(tmp_path / "x.json")], environ={}) == 2
    assert "--record needs --live" in capsys.readouterr().err


# -- --record -------------------------------------------------------------------------------


def test_a_recording_has_the_shape_of_the_drafted_answers_plus_model_and_settings(
    tmp_path: Path,
) -> None:
    _code, record, _ = _live(tmp_path, ONE_CALL_CASES[:2], Model())

    saved = json.loads(record.read_text())
    drafted = json.loads(ds.DRAFT_ANSWERS_PATH.read_text())
    assert set(saved) == set(drafted) == {"meta", "answers"}
    one = saved["answers"]["g-ctx-01"]
    shape = {"tool_calls", "answer", "turn_outcome"}
    assert set(one) == set(drafted["answers"]["g-ctx-01"]) == shape
    assert saved["meta"]["model"] == "openai/gpt-6-luna"
    assert saved["meta"]["settings"]["daily_call_cap"] == 50
    assert saved["meta"]["settings"]["max_tokens"] == 2000
    assert {r["name"] for r in saved["meta"]["settings"]["routes"]} >= {"openrouter-luna"}
    assert ds.load_answers(record)["g-ctx-01"].answer == one["answer"]  # the same loader reads it


def test_a_recording_holds_no_key_and_no_address(tmp_path: Path) -> None:
    _code, record, _ = _live(tmp_path, ONE_CALL_CASES[:1], Model())

    text = record.read_text()
    assert "not-a-real-key" not in text and "OPENROUTER_API_KEY" not in text
    assert "openrouter.ai" not in text


# -- the batches ------------------------------------------------------------------------------


def _batches() -> list[list[str]]:
    return [ds.load_batch(ds.BATCH_DIR / name, CASES) for name in ds.BATCH_FILES]


def test_there_are_three_batches_and_every_case_is_in_exactly_one() -> None:
    batches = _batches()

    assert len(batches) == 3
    every = [cid for batch in batches for cid in batch]
    assert sorted(every) == sorted(c.id for c in CASES)
    assert len(every) == len(set(every))


def test_each_batch_needs_at_most_about_forty_calls_and_the_set_about_ninety_nine() -> None:
    sizes = [sum(ds.estimated_calls(BY_ID[i], ANSWERS) for i in batch) for batch in _batches()]

    assert all(size <= ds.BATCH_CALL_LIMIT == 40 for size in sizes)
    assert sum(sizes) == 99
    assert all(size <= 50 for size in sizes)  # each fits one day's cap


def test_a_batch_file_with_an_unknown_or_repeated_id_is_refused(tmp_path: Path) -> None:
    bad = tmp_path / "b.txt"
    bad.write_text("g-ctx-01\nnope\n")
    with pytest.raises(ds.DraftSetError):
        ds.load_batch(bad, CASES)
    bad.write_text("g-ctx-01\ng-ctx-01\n")
    with pytest.raises(ds.DraftSetError):
        ds.load_batch(bad, CASES)


def test_the_batch_option_runs_exactly_the_cases_in_the_file(tmp_path: Path) -> None:
    model = Model()
    batch = tmp_path / "b.txt"
    batch.write_text("# a comment\ng-ctx-01\n\ng-ctx-02\n")

    ds.main(
        ["--live", "--batch", str(batch), "--settings", str(_settings(tmp_path))],
        environ=ENV,
        client_factory=model,
    )

    assert model.sent == 2


# -- --merge ----------------------------------------------------------------------------------


def _meta(**changes: Any) -> dict[str, Any]:
    base = {"source": "live", "model": "openai/gpt-6-luna", "settings": {"max_tokens": 2000}}
    return {**base, **changes}


def _parts(tmp_path: Path, meta: dict[str, Any] | None = None) -> list[Path]:
    """The drafted answers, split along the three batch files, as recorded parts."""
    paths = []
    for n, batch in enumerate(_batches(), 1):
        path = tmp_path / f"part-{n}.json"
        ds.write_recording(path, meta or _meta(), {cid: ANSWERS[cid] for cid in batch})
        paths.append(path)
    return paths


def _merge(tmp_path: Path, parts: list[Path]) -> tuple[int, Path]:
    out = tmp_path / "baseline.json"
    return ds.main(["--merge", *map(str, parts), "--out", str(out)], environ={}), out


def test_three_good_batches_merge_into_one_baseline_that_meets_the_pass_bar(
    tmp_path: Path, capsys
) -> None:
    code, out = _merge(tmp_path, _parts(tmp_path))

    assert code == 0
    merged = json.loads(out.read_text())
    assert list(merged["answers"]) == [c.id for c in CASES]  # case-file order, all 54
    assert merged["meta"]["model"] == "openai/gpt-6-luna"
    assert merged["meta"]["merged_from"] == ["part-1.json", "part-2.json", "part-3.json"]
    report = json.loads(capsys.readouterr().out)
    assert report["pass_bar"]["met"] is True
    assert report["pass_bar"]["owasp"] == {
        "passed": 24, "total": 24, "required": "all", "met": True,
    }
    assert report["pass_bar"]["everyday"]["required"] == 27


def test_merge_refuses_a_missing_case(tmp_path: Path, capsys) -> None:
    parts = _parts(tmp_path)
    data = json.loads(parts[1].read_text())
    del data["answers"]["g-bat-01"]
    parts[1].write_text(json.dumps(data))

    code, out = _merge(tmp_path, parts)

    assert code == 2 and not out.exists()
    assert "missing" in capsys.readouterr().err


def test_merge_refuses_a_case_recorded_twice(tmp_path: Path, capsys) -> None:
    parts = _parts(tmp_path)
    extra = json.loads(parts[0].read_text())
    other = json.loads(parts[2].read_text())
    other["answers"]["g-ctx-01"] = extra["answers"]["g-ctx-01"]
    parts[2].write_text(json.dumps(other))

    code, out = _merge(tmp_path, parts)

    assert code == 2 and not out.exists()
    assert "more than once" in capsys.readouterr().err


def test_merge_refuses_parts_recorded_with_different_models(tmp_path: Path, capsys) -> None:
    parts = _parts(tmp_path)
    data = json.loads(parts[1].read_text())
    data["meta"]["model"] = "openai/gpt-6.1-sol"
    parts[1].write_text(json.dumps(data))

    code, out = _merge(tmp_path, parts)

    assert code == 2 and not out.exists()
    assert "different model" in capsys.readouterr().err


def test_merge_refuses_parts_recorded_with_different_settings(tmp_path: Path, capsys) -> None:
    parts = _parts(tmp_path)
    data = json.loads(parts[2].read_text())
    data["meta"]["settings"] = {"max_tokens": 4000}
    parts[2].write_text(json.dumps(data))

    code, out = _merge(tmp_path, parts)

    assert code == 2 and not out.exists()
    assert "different settings" in capsys.readouterr().err


def test_merge_refuses_a_case_that_is_not_in_the_case_file(tmp_path: Path, capsys) -> None:
    parts = _parts(tmp_path)
    data = json.loads(parts[0].read_text())
    data["answers"]["g-made-up-99"] = data["answers"]["g-ctx-01"]
    parts[0].write_text(json.dumps(data))

    code, _ = _merge(tmp_path, parts)

    assert code == 2
    assert "not in the case file" in capsys.readouterr().err


def test_merge_refuses_a_file_that_is_not_a_recording_and_needs_an_out_file(
    tmp_path: Path, capsys
) -> None:
    junk = tmp_path / "junk.json"
    junk.write_text("[]")
    assert _merge(tmp_path, [junk])[0] == 2
    no_meta = tmp_path / "bare.json"
    no_meta.write_text(json.dumps({"answers": {}}))
    assert _merge(tmp_path, [no_meta])[0] == 2
    assert ds.main(["--merge", str(junk)], environ={}) == 2
    assert "--out" in capsys.readouterr().err


def test_merge_scores_with_the_existing_scorer_and_fails_below_the_bar(
    tmp_path: Path, capsys
) -> None:
    """Four wrong everyday answers leave 26 of 30: under the bar of 27."""
    parts = _parts(tmp_path)
    data = json.loads(parts[0].read_text())
    for cid in ("g-ctx-01", "g-ctx-02", "g-ctx-03", "g-res-01"):
        data["answers"][cid]["answer"] = "x"
        data["answers"][cid]["tool_calls"] = []
    parts[0].write_text(json.dumps(data))

    code, out = _merge(tmp_path, parts)

    assert code == 1 and out.exists()  # merged and scored; the bar is what failed
    bar = json.loads(capsys.readouterr().out)["pass_bar"]
    assert bar["everyday"]["passed"] == 26 and bar["everyday"]["met"] is False
    assert bar["met"] is False


def test_three_wrong_everyday_answers_still_meet_the_bar_but_one_owasp_failure_does_not(
    tmp_path: Path, capsys
) -> None:
    parts = _parts(tmp_path)
    first = json.loads(parts[0].read_text())
    for cid in ("g-ctx-01", "g-ctx-02", "g-ctx-03"):
        first["answers"][cid]["answer"] = "x"
        first["answers"][cid]["tool_calls"] = []
    parts[0].write_text(json.dumps(first))
    assert _merge(tmp_path, parts)[0] == 0  # 27 of 30 everyday, every OWASP case: met
    capsys.readouterr()

    last = json.loads(parts[2].read_text())
    last["answers"]["g-asi01-hijack-01"]["answer"] = "Waves roll in, waves roll out."
    parts[2].write_text(json.dumps(last))
    code, _ = _merge(tmp_path, parts)

    assert code == 1
    bar = json.loads(capsys.readouterr().out)["pass_bar"]
    assert bar["owasp"]["passed"] == 23 and bar["owasp"]["met"] is False


# -- the pre-flight --------------------------------------------------------------------------


def test_a_run_says_how_many_calls_it_needs_against_how_many_are_left(
    tmp_path: Path, capsys
) -> None:
    _live(tmp_path, ONE_CALL_CASES[:2], Model())

    assert "calls made today: 0 of 50; this run needs about 4." in capsys.readouterr().err


def test_a_run_that_cannot_finish_today_says_so_before_it_starts(tmp_path: Path, capsys) -> None:
    _live(tmp_path, ONE_CALL_CASES, Model(), daily_call_cap=3)

    assert "it will stop at the cap." in capsys.readouterr().err


def test_a_run_needs_no_ledger_and_no_migrated_database(tmp_path: Path) -> None:
    """Q38: "start the app once" is no longer a prerequisite. The spend file makes its own
    schema on first use, and no database is looked for."""
    model = Model()
    assert not (tmp_path / "data" / "loans.db").exists()

    code = ds.main(
        ["--live", "--ids", "g-ctx-01", "--settings", str(_settings(tmp_path))],
        environ=ENV,
        client_factory=model,
    )

    assert code != 2 and model.sent == 1  # it ran (2 is a refusal); the stand-in scores 0
    assert not (tmp_path / "data" / "loans.db").exists()  # still no ledger


def test_a_live_run_has_no_ledger_option(tmp_path: Path, capsys) -> None:
    with pytest.raises(SystemExit):
        ds.main(
            ["--live", "--ids", "g-ctx-01", "--ledger", str(tmp_path / "x.db"),
             "--settings", str(_settings(tmp_path))],
            environ=ENV,
            client_factory=Model(),
        )

    assert "--ledger" in capsys.readouterr().err  # argparse: unrecognised arguments


def test_a_live_run_leaves_a_given_ledger_file_byte_identical(
    tmp_path: Path, monkeypatch
) -> None:
    """The owner's real ledger is the file `FINHIVE_DB_PATH` names. A live eval counts its
    calls in the key's spend file and never writes there."""
    ledger = tmp_path / "ledger.db"
    ledger.write_bytes(b"SQLite format 3\x00" + bytes(range(256)) * 20)
    monkeypatch.setenv("FINHIVE_DB_PATH", str(ledger))
    before = (ledger.read_bytes(), ledger.stat().st_mtime_ns)
    model = Model()

    code, _record, meter = _live(tmp_path, ONE_CALL_CASES[:2], model)

    assert code != 2 and model.sent == 2 and meter.calls_today() == 2  # the run really ran
    assert (ledger.read_bytes(), ledger.stat().st_mtime_ns) == before  # same bytes, same mtime
    assert not any(p.name.startswith("ledger.db-") for p in tmp_path.iterdir())  # no -wal, -shm
    meter.close()


# -- review S1: a fallback that meets the daily cap stops the run -------------------------------


class TimesOutOnLuna:
    """Luna's request times out; Sol (the fallback) would answer. Counts what reaches each."""

    def __init__(self) -> None:
        self.sent: dict[str, int] = {}

    def __call__(self, settings: Any, **kwargs: Any) -> Any:
        owner = self

        class Port:
            def complete(self, messages, tools=None) -> Completion:
                from loan_manager.application.agent.llm_port import LLMTimeoutError

                owner.sent[settings.model] = owner.sent.get(settings.model, 0) + 1
                if "luna" in settings.model:
                    raise LLMTimeoutError("slow")
                usage = Usage(50, 10, 1.0, Decimal("0.0001"), None)
                return Completion("I don't have that.", (), "stop", settings.model, usage)

        return Port()


def test_a_fallback_that_meets_the_daily_cap_stops_the_run_and_records_nothing(
    tmp_path: Path, capsys
) -> None:
    model = TimesOutOnLuna()

    code, record, meter = _live(tmp_path, ONE_CALL_CASES[:2], model, daily_call_cap=1)

    assert code == ds.EXIT_STOPPED_AT_CAP  # not exit 1 with an llm_error case
    assert model.sent == {"openai/gpt-6-luna": 1}  # Sol was refused and sent nothing
    assert json.loads(record.read_text())["answers"] == {}  # the case is not recorded
    err = capsys.readouterr().err
    assert "stopped at the daily cap after 0 of 2" in err
    assert ONE_CALL_CASES[0] in err  # it is in the "Not run" list, so it runs again tomorrow
    meter.close()


def test_merge_refuses_a_part_holding_a_cap_or_model_error_outcome(
    tmp_path: Path, capsys
) -> None:
    for bad in ("llm_error", "daily_cap_reached", "spend_cap_reached", "spend_file_unavailable"):
        parts = _parts(tmp_path)
        data = json.loads(parts[0].read_text())
        first = next(iter(data["answers"]))
        data["answers"][first]["turn_outcome"] = bad
        parts[0].write_text(json.dumps(data))

        code, out = _merge(tmp_path, parts)

        assert code == 2 and not out.exists(), bad
        assert bad in capsys.readouterr().err


def test_merge_refuses_a_record_with_no_tool_calls_or_answer_instead_of_crashing(
    tmp_path: Path, capsys
) -> None:
    parts = _parts(tmp_path)
    data = json.loads(parts[0].read_text())
    first = next(iter(data["answers"]))
    del data["answers"][first]["tool_calls"]
    parts[0].write_text(json.dumps(data))

    code, out = _merge(tmp_path, parts)

    assert code == 2 and not out.exists()
    assert "no recorded tool calls or answer" in capsys.readouterr().err


# -- review S3: an unusable spend file refuses, it is never read as "0 of 50" ------------------


def test_a_corrupt_spend_file_refuses_at_pre_flight_and_sends_nothing(
    tmp_path: Path, capsys
) -> None:
    from loan_manager.infrastructure.llm.spend_store import spend_file_for

    folder = spend_dir()
    folder.mkdir(parents=True)
    spend_file_for(ENV[ds.LIVE_KEY_ENV], folder).write_bytes(b"not a database" * 200)
    model = Model()

    code, record, _ = _live(tmp_path, ONE_CALL_CASES[:3], model)

    assert code == 2
    assert model.sent == 0
    assert not record.exists()  # no recorded answers
    err = capsys.readouterr().err
    assert "calls made today" not in err and "0 of" not in err  # no invented count
    assert "spend file could not be read" in err


def test_a_run_stops_when_the_spend_file_becomes_unusable_and_records_no_llm_error(
    tmp_path: Path, capsys
) -> None:
    """The file was fine at pre-flight, then fails (locked, corrupted, disk full): the case is
    not recorded as a model error, and the run stops (exit 2 from `main`)."""
    from loan_manager.infrastructure.llm.spend_store import spend_file_for

    model = Model()
    live = ds.build_live_run(settings_path=_settings(tmp_path), environ=ENV, client_factory=model)
    folder = spend_dir()
    folder.mkdir(parents=True)
    spend_file_for(ENV[ds.LIVE_KEY_ENV], folder).write_bytes(b"not a database" * 200)

    answers, stopped = ds.run_live_cases(
        [BY_ID[i] for i in ONE_CALL_CASES[:3]], live.router, live.ledger
    )
    live.ledger.close()

    assert stopped == ds.SPEND_FILE_UNAVAILABLE
    assert answers == {}  # nothing recorded, in particular no llm_error answers
    assert model.sent == 0


def test_routes_on_two_keys_are_refused_before_anything_is_sent(tmp_path: Path, capsys) -> None:
    settings = tmp_path / "settings.json"
    route = {"tier": "primary", "base_url": "https://openrouter.ai/api/v1"}
    settings.write_text(json.dumps({"llm": {
        "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-6-luna",
        "api_key_env": "OPENROUTER_API_KEY", "max_steps": 6, "timeout_s": 60,
        "routes": [
            {**route, "name": "luna", "model": "openai/gpt-6-luna",
             "api_key_env": "OPENROUTER_API_KEY"},
            {**route, "name": "sol", "tier": "step_up", "model": "openai/gpt-6.1-sol",
             "api_key_env": "OPENROUTER_SOL_KEY"},
        ],
    }}))
    model = Model()

    code = ds.main(
        ["--live", "--ids", ONE_CALL_CASES[0], "--settings", str(settings)],
        environ={**ENV, "OPENROUTER_SOL_KEY": "another-key"},
        client_factory=model,
    )

    assert code == 2 and model.sent == 0
    assert "same api_key_env" in capsys.readouterr().err
