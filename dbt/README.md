# dbt model contracts

dbt here is the **contract for the Postgres migrations** (ARB D-19 item 22). It
reads the tables `migrations/0001`-`0005` create and never changes them. If a
migration changes what a table is, `dbt build` fails.

## What the contracts guard

- **Names and types.** Every table has a staging model (`models/staging/stg_<table>.sql`)
  with `contract: {enforced: true}` and the exact Postgres `data_type` of each column.
- **Constraints.** The staging models carry `not_null`, `primary_key` and `unique`
  constraints. Catalog tests (`macros/catalog_tests.sql`) read Postgres's own catalogs
  to check the *source* tables still have their NOT NULL, PRIMARY KEY, UNIQUE, foreign
  keys, CHECK on `users.role`, and the exact type (including `numeric(5,2)`). The
  catalog tests exist because a contract on an empty test database cannot see a dropped
  constraint: an empty table holds zero rows that could violate it.
- **Relationships and accepted values.** `relationships` tests for every foreign key
  and `accepted_values` for the status-like columns (`users.role`, `loans.status`,
  `reports.status`, `reports.report_mode`, `report_records.extension_period_unit`,
  `proposed_mutations.status`). The last one is provisional: no migration or code
  defines the set yet, so it warns instead of failing.
- **Encrypted columns.** `*_ct` (ciphertext) and `*_bidx` (blind index) columns are
  contracted by type only. Nothing here decrypts them and no mart reads them.
- **Marts: counts and statuses only (OQ-04).** `models/marts/` has loans by status per
  org, reports by status per org, proposed mutations by status, and audit events per day.
  No amount column and no sum or average of money.

## How CI runs it

The `Postgres integration` job (a required check, name unchanged) runs, after
`pytest tests/integration`:

1. `python -m finhive.db.migrate` applies the migrations to `public` of `finhive_test`.
   The pytest lane works in its own schema and drops it, so nothing is left behind.
2. `pip install dbt-core==1.11.17 dbt-postgres==1.11.0` (this job only).
3. `dbt build --profiles-dir .` in `dbt/`.

A migration that changes a column type fails at the contract check; one that drops a
constraint fails a catalog test; one that adds a column nobody contracted fails the
contract's column count.

## The fast local guard is a supplement

`pytest tests/unit/test_dbt_contracts_guard.py` needs no database. It compares the
tables and columns in the migrations with the dbt YAML, and fails if a mart mentions an
amount. It is **not the gate**: it reads text, so it cannot see a changed type or a
dropped constraint. The gate is `dbt build` against applied migrations in CI.

## Run it locally

Use a disposable database only, never the dev ledger. `dbt/macros/assert_disposable_database.sql`
refuses any database whose name does not end in `_test`, `_scratch` or `_ci`.

```bash
# 1. A throwaway Postgres 16 (any one will do)
docker run --rm -d --name finhive-dbt-scratch -p 55432:5432 \
  -e POSTGRES_USER=finhive -e POSTGRES_PASSWORD=finhive -e POSTGRES_DB=finhive_scratch postgres:16

# 2. Apply the migrations
DATABASE_URL=postgresql://finhive:finhive@localhost:55432/finhive_scratch python -m finhive.db.migrate

# 3. Install dbt (pinned) in its own venv and build
python -m venv .venv-dbt && .venv-dbt/bin/pip install "dbt-core==1.11.17" "dbt-postgres==1.11.0"
cd dbt
DBT_PG_HOST=localhost DBT_PG_PORT=55432 DBT_PG_USER=finhive DBT_PG_DB=finhive_scratch \
DBT_ENV_SECRET_PG_PASSWORD=finhive ../.venv-dbt/bin/dbt build --profiles-dir .
```

`dbt parse` and `dbt ls` need the same environment variables set (any values, with a
database name ending in `_test`) but no running database.
