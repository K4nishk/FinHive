---
name: finhive-conventions
description: How to write code that fits the FinHive codebase, and where things live. Load before writing, moving or reviewing code under src/FinHive (placing a module in the right layer, adding a use case, repository, DTO, entity or value object, wiring the Container), before touching the screens in web/ or the API in finhive_app/api (tables, column filters, themes and colours), when choosing a library or checking a version constraint, when looking for a file, doc or artefact in the repo, and before creating or importing a FinHive Linear issue.
---

# FinHive conventions

Reference material moved out of `CLAUDE.md` so it does not ride along on every task and
every subagent. Everything here is as binding as `CLAUDE.md`; it is just not needed on
every turn. `CLAUDE.md` keeps the always-on rules: business rules, data protection,
testing, prohibitions.

---

## Where things are

```
/input/*                          Requirements and prompt specs (read-only reference)
/output/<Title>/<run_order>/*     Design artefacts per run (ARD, WIKI, FINAL_REVIEW, docs/)
/src/<Title>/*                    Source code
/.claude/skills/*                 Skill definitions (markdown)
/web/*                            The screens (React, TypeScript, AG Grid)
```

- **Input**: `/input/REQUIREMENTS.md` (authoritative business spec — only its storage
  claims are superseded; `src/` is the truth there), `/input/prompt*.md` (build/fix
  prompts)
- **Output**: `/output/Loan Manager/` (design artefacts; the folder keeps its old name)
- **WIKI**: `/output/Loan Manager/run_8/WIKI.md` — written for the legacy desktop app.
  The business rules still apply; its file index does not.
- **ARD**: `/output/Loan Manager/run_8/ARD.md` — the desktop-era architecture.

### FinHive source (`/src/FinHive/finhive_app/`)

```
web_service.py       Entry point on this computer: serves the API and the built screens on 127.0.0.1:8765
hosted_service.py    Entry point for a server
config.py            All path constants: DATA_DIR, DB_PATH, LOG_FILE, RECOVERY_FILE, etc.
container.py         DI wiring: Container class
api/                 Layer 4: FastAPI app, routers/, models/, middleware
domain/              Layer 1: entities, value_objects, services, repositories (interfaces), events, errors
application/         Layer 2: use_cases/, dtos/, interfaces/, agent/, event_bus.py
infrastructure/      Layer 3: database/ (ORM models, session, UoW, encrypted types), repositories/,
                              csv/ (import/export), recovery/, logging/, migrations/, security/,
                              auth/, llm/, tracing/, seed/
```

The screens are in `web/src/`: `features/` (one folder for each screen), `api/`, `auth/`,
`components/ui/`, `lib/`, `index.css` (colour and size tokens). The old desktop app
(PySide6) is legacy and is not in this repo (Q208).

---

## Language and framework constraints

- Python 3.11 to 3.13 (`requires-python = ">=3.11,<3.14"`, decisions Q24 and Q25). CI
  runs MVP1 regression on all three and the rest on 3.13; the launchers prefer 3.13 and
  refuse anything outside the range. 3.10 and 3.14 are not supported (`asyncpg` has no
  cp314 wheel).
- React, TypeScript, Vite, Tailwind, AG Grid Community (`web/package.json`).
- SQLAlchemy >= 2.0 ORM, **sync**, on SQLite by default and on Postgres when
  `FINHIVE_DATABASE_URL` is set. No raw SQL outside `migrations/`.
- Alembic for schema migrations.
- Pydantic >= 2.5 for all DTOs: `BaseModel`, field validators, model validators.
- `python-dateutil` (`relativedelta`) for date arithmetic. No manual month maths.
- `openpyxl` for XLSX. No other Excel library.
- `Decimal`, never `float`, for money. `ROUND_HALF_UP`, quantised to two places.
- Dates stored and compared as `datetime.date`, ISO 8601.
- Enums as `str, Enum` for serialisation (see `domain/value_objects/status.py`).

---

## Layers in detail

`Presentation (api/, web/) → Application → Domain ← Infrastructure`. Dependency flows
inward only. Some routers and use cases already import `infrastructure/`; do not add more.

- **Domain** (`domain/`): pure Python. No imports from `infrastructure/`,
  `api/` or SQLAlchemy. Entities, value objects, domain services,
  repository interfaces, domain events, domain errors.
- **Application** (`application/`): use cases and DTOs only. Imports `domain/` only. No
  DB queries, no UI code.
- **Infrastructure** (`infrastructure/`): implements the domain repository interfaces.
  Imports `domain/` and SQLAlchemy. Translates storage failures into domain
  errors (e.g. a `DecryptionError` becomes `DataUnreadableError`).
- **Presentation** (`api/`, `web/`): routers call use cases; the screens call the API.
  No business logic, no direct repository access.

If logic needs an import that crosses a boundary in the wrong direction, restructure
instead of importing. Note that `lint-imports` covers the `finhive` package only, not
`finhive_app`: for this app the layering is enforced by review, not by CI.

**Dependency injection**: constructor injection via `Container` (`container.py`). No DI
framework, and no service locator beyond `Container`.

---

## Presentation conventions

- **Tables**: AG Grid Community. The two lists share `web/src/features/securities/SpreadsheetTab.tsx`;
  phone widths are in `phoneColumns.ts` beside it.
- **Filters**: `ExactValueFilter.tsx` and `filterLogic.ts`, in the same folder.
- **Filter checkpoints** (sample data): `bg3` → 2 records (b3, b4); `dg3` → 4 records
  (b6, b7, b8, b9). Exact match, not substring: `bg1` must not match `bg13`.
- **Theme**: every colour is a token in `web/src/index.css`. Never hardcode hex in a component.
- **Text**: do not give the page HTML strings (`src/FinHive/tests/security/test_web_sinks.py`).
- **Phones**: check 360 px and 390 px wide, also with Text size set to Largest.
- **Storage errors**: an unreadable ledger and an empty one must not look alike.

---

## Coding conventions

- PEP 8.
- Python modules: lowercase with underscores (`interest_calculator.py`). Agent and skill files:
  lowercase with hyphens (`python-reviewer.md`).
- `from __future__ import annotations` at the top of every module.
- `Optional[X]` for dataclass fields, `X | None` in function signatures.
- Dataclasses for domain entities, Pydantic `BaseModel` for DTOs. Do not mix.
- Frozen dataclasses for value objects (`@dataclass(frozen=True)`).
- Use cases are classes with an `execute()` method, one per file, each with a test file.
- Repositories return domain entities, never ORM models; map inside the repository.
- Normalise `borrower_name`, `borrower_group`, `depositor_name`, `depositor_group` to
  lowercase at write time.
- Amounts are non-negative whole INR rupees: `Money` value object or `Field(ge=0)`.
  Negative derived amounts are rejected by design.
- Log with `get_logger(__name__)` from `infrastructure/logging/logger.py`. No `print()`
  in production code.

---

## Linear (FinHive specifics)

Invoke the `write-linear-issue` skill first; it carries the team-wide conventions. Team
`KCH` is shared with other products (Aegis, AssetAuditor).

- **Product label**: `product:finhive` on every issue, always first.
- **Projects**: `FinHive <milestone> · <name>`, e.g. `FinHive M1a · Local Setup, Login &
  Encryption`.
- **Workstream labels**: `ops`, `ci-cd`, `data`, `security`, `backend`, `business-logic`,
  `frontend`, `agent`, `auth`, `testing`, `observability`, `docs`.
- **Source of truth**, split by milestone. Row order is build order in both; never
  re-sort either.
  - `output/Loan Manager/mvp1.1/linear_import.csv` — **M1.1** (KCH-222…253), generated
    by `ops/gen_m11_csv.py`. Edit the generator, not the CSV.
  - `output/Loan Manager/mvp2/linear_import.csv` — M0 and M1a…M5.
  - KCH-99, 100, 105 and 114 still live in the mvp2 CSV under the old M1a project name.
    They were re-milestoned in Linear, not moved between files.
  - Issues created directly in Linear (e.g. KCH-254) and descriptions rewritten there
    (e.g. KCH-230) are not in the CSVs. The seeder is idempotent by title, so re-seeding
    does not duplicate them.
- **Import**: `python3 ops/seed_linear.py` (dry run), then `--apply`.
