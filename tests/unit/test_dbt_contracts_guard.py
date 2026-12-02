"""Fast local guard for the dbt model contracts (ARB D-19 item 22).

THIS IS A SUPPLEMENT, NOT THE GATE. It reads migration text and dbt YAML and
compares names. It cannot see a type that changed, a constraint that was
dropped, or an FK that no longer applies, because none of that is in the text
until Postgres has run it. The real gate is `dbt build` against the applied
migrations in the `postgres-integration` CI job (see dbt/README.md). What this
guard buys is a failure in seconds, with no database, for the commonest slip:
a migration adds a table or column and nobody contracts it.

It fails when:
  * a table or column the migrations leave in place has no contracted staging
    model / source entry, or the model's declared data_type differs from the
    migration's (after normalising to Postgres names);
  * a staging model is not `contract: {enforced: true}`;
  * a mart mentions a money column (OQ-04: counts and statuses only), an
    encrypted `_ct` column, a blind index `_bidx`, or sums / averages anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
DBT = ROOT / "dbt"
STAGING = DBT / "models" / "staging"
MARTS = DBT / "models" / "marts"

_TYPE_NAMES = {
    "uuid": "uuid",
    "text": "text",
    "timestamptz": "timestamp with time zone",
    "bigint": "bigint",
    "integer": "integer",
    "smallint": "smallint",
    "date": "date",
    "boolean": "boolean",
    "bytea": "bytea",
}
_MONEY = re.compile(r"amount|chq|cost", re.IGNORECASE)
_FORBIDDEN_IN_MARTS = re.compile(
    r"amount|chq|cost|_ct\b|_bidx\b|\bsum\s*\(|\bavg\s*\(", re.IGNORECASE
)


@dataclass
class Table:
    columns: dict[str, str] = field(default_factory=dict)  # name -> pg type


def _split_top_level(text: str) -> list[str]:
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _normalise_type(raw: str) -> str:
    raw = re.sub(r"\s+", "", raw.lower())
    numeric = re.fullmatch(r"numeric\((\d+),(\d+)\)", raw)
    if numeric:
        return f"numeric({numeric.group(1)},{numeric.group(2)})"
    return _TYPE_NAMES[raw]


_COLUMN_TYPE = re.compile(
    r"^(?P<name>\w+)\s+(?P<type>numeric\s*\(\s*\d+\s*,\s*\d+\s*\)|\w+)", re.IGNORECASE
)
_TABLE_LEVEL = ("primary", "unique", "foreign", "constraint", "check")


def parse_migrations(directory: Path = MIGRATIONS) -> dict[str, Table]:
    """The tables and columns that exist once every migration has run."""
    tables: dict[str, Table] = {}
    for path in sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql")):
        sql = re.sub(r"--[^\n]*", "", path.read_text())
        for stmt in (s.strip() for s in sql.split(";")):
            create = re.match(
                r"CREATE\s+TABLE\s+(\w+)\s*\((.*)\)\s*$", stmt, re.I | re.S
            )
            if create:
                table = tables.setdefault(create.group(1), Table())
                for item in _split_top_level(create.group(2)):
                    if item.split()[0].lower() in _TABLE_LEVEL:
                        continue
                    col = _COLUMN_TYPE.match(item)
                    assert col, f"{path.name}: cannot read column: {item!r}"
                    table.columns[col["name"]] = _normalise_type(col["type"])
                continue
            alter = re.match(r"ALTER\s+TABLE\s+(\w+)\s+(.*)$", stmt, re.I | re.S)
            if alter:
                table = tables[alter.group(1)]
                for action in _split_top_level(alter.group(2)):
                    drop = re.match(r"DROP\s+COLUMN\s+(\w+)", action, re.I)
                    add = re.match(r"ADD\s+COLUMN\s+(.*)$", action, re.I | re.S)
                    if drop:
                        del table.columns[drop.group(1)]
                    elif add:
                        col = _COLUMN_TYPE.match(add.group(1))
                        assert col, f"{path.name}: cannot read column: {action!r}"
                        table.columns[col["name"]] = _normalise_type(col["type"])
    return tables


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def _models(directory: Path) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for yml in sorted(directory.glob("*.yml")):
        for model in _load(yml).get("models", []) or []:
            found[model["name"]] = model
    return found


def _sources() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for yml in sorted(STAGING.glob("*.yml")):
        for source in _load(yml).get("sources", []) or []:
            for table in source.get("tables", []):
                found[table["name"]] = table
    return found


def _columns(model: dict) -> dict[str, str]:
    return {c["name"]: str(c.get("data_type", "")).lower() for c in model.get("columns", [])}


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"\{#.*?#\}", "", sql, flags=re.S)
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.S)
    return re.sub(r"--[^\n]*", "", sql)


def _contract_problems(
    migrated: dict[str, Table], models: dict[str, dict], sources: dict[str, dict],
    staging_dir: Path = STAGING,
) -> list[str]:
    problems: list[str] = []
    for name, table in sorted(migrated.items()):
        model = models.get(f"stg_{name}")
        if model is None:
            problems.append(f"table {name}: no model stg_{name}")
        else:
            if not (model.get("config", {}).get("contract", {}) or {}).get("enforced"):
                problems.append(f"stg_{name}: contract.enforced is not true")
            declared = _columns(model)
            for col, pg_type in table.columns.items():
                if col not in declared:
                    problems.append(f"stg_{name}: column {col} has no contracted entry")
                elif declared[col] != pg_type:
                    problems.append(
                        f"stg_{name}.{col}: data_type {declared[col]!r}, migrations say {pg_type!r}"
                    )
            for col in sorted(set(declared) - set(table.columns)):
                problems.append(f"stg_{name}: column {col} is not in the migrations")
            if not (staging_dir / f"stg_{name}.sql").is_file():
                problems.append(f"stg_{name}.sql is missing")
        source = sources.get(name)
        if source is None:
            problems.append(f"table {name}: not declared as a dbt source")
        else:
            src_cols = {c["name"] for c in source.get("columns", [])}
            for col in sorted(set(table.columns) - src_cols):
                problems.append(f"source {name}: column {col} not declared")
    for extra in sorted(set(models) - {f"stg_{t}" for t in migrated}):
        problems.append(f"model {extra} matches no migrated table")
    return problems


def _mart_problems(marts_dir: Path = MARTS) -> list[str]:
    problems: list[str] = []
    for sql_file in sorted(marts_dir.glob("*.sql")):
        for hit in _FORBIDDEN_IN_MARTS.finditer(_strip_comments(sql_file.read_text())):
            problems.append(f"{sql_file.name}: mentions {hit.group(0)!r} (OQ-04)")
    for model in _models(marts_dir).values():
        for col in _columns(model):
            if _FORBIDDEN_IN_MARTS.search(col):
                problems.append(f"mart {model['name']}: column {col} (OQ-04)")
        if not (model.get("config", {}).get("contract", {}) or {}).get("enforced"):
            problems.append(f"mart {model['name']}: contract.enforced is not true")
    return problems


def test_migrations_parse_to_the_expected_tables() -> None:
    migrated = parse_migrations()
    assert set(migrated) == {
        "orgs", "users", "loans", "loan_meta", "loan_history", "reports",
        "report_records", "report_meta", "proposed_mutations", "agent_turns",
    }
    # The parser must follow 0003's DROP/ADD, or the guard checks stale columns.
    assert "amount" not in migrated["loans"].columns
    assert migrated["loans"].columns["amount_ct"] == "bytea"
    assert migrated["report_records"].columns["interest_rate"] == "numeric(5,2)"


def test_every_migrated_table_and_column_is_contracted() -> None:
    problems = _contract_problems(parse_migrations(), _models(STAGING), _sources())
    assert not problems, "\n".join(problems)


def test_marts_use_counts_and_statuses_only() -> None:
    assert list(MARTS.glob("*.sql")), "no marts found"
    problems = _mart_problems()
    assert not problems, "\n".join(problems)


def test_money_columns_exist_so_the_mart_rule_is_not_vacuous() -> None:
    money = [
        (t, c) for t, tab in parse_migrations().items() for c in tab.columns if _MONEY.search(c)
    ]
    assert money, "the amount pattern no longer matches any migrated column"


@pytest.mark.parametrize("bad", ["alter_add_column", "mart_amount"])
def test_the_guard_notices_a_regression(tmp_path: Path, bad: str) -> None:
    """Self-test on a scratch copy: the checks above are not trivially green."""
    if bad == "alter_add_column":
        scratch = tmp_path / "migrations"
        scratch.mkdir()
        for f in MIGRATIONS.glob("*.sql"):
            (scratch / f.name).write_text(f.read_text())
        (scratch / "0006_x.sql").write_text("ALTER TABLE orgs ADD COLUMN region TEXT;")
        problems = _contract_problems(parse_migrations(scratch), _models(STAGING), _sources())
        assert any("orgs" in p and "region" in p for p in problems)
    else:
        marts = tmp_path / "marts"
        marts.mkdir()
        (marts / "m.sql").write_text("select org_id, sum(amount_ct) from x group by 1")
        assert any("OQ-04" in p for p in _mart_problems(marts))


def test_proposed_mutations_status_set_matches_the_api_and_is_an_error() -> None:
    """Q3: one status set, the API's words, enforced at error (not warn)."""
    status = next(
        c for c in _models(STAGING)["stg_proposed_mutations"]["columns"] if c["name"] == "status"
    )
    tests = [t["accepted_values"] for t in status["data_tests"] if "accepted_values" in t]
    assert len(tests) == 1
    assert tests[0]["arguments"]["values"] == ["pending", "approved", "rejected", "reverted"]
    assert tests[0].get("config", {}).get("severity") == "error"
    description = status["description"].lower()
    assert "reports" in description and "dormant" in description
