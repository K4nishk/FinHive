# ARB Decision Log — FinHive Loan Manager MVP2

**Status**: LIVE — this is the authoritative record. ARD `§24` (v2.0.0) and `§10` (v2.1.0) are superseded by this file where they disagree.
**Last updated**: 2026-09-07

---

## Architecture decisions — APPROVED 2026-09-07

All seven from ARD v2.0.0 §24, approved without modification.

| ID | Decision | Status |
|---|---|---|
| D-1 | Raw SQL instead of an ORM, with the four mandated mitigations | ✅ APPROVED |
| D-2 | Agent mutations always require human approval | ✅ APPROVED |
| D-3 | Modular monolith, not microservices; boundaries CI-enforced | ✅ APPROVED |
| D-4 | Groq as primary LLM via LiteLLM | ✅ APPROVED |
| D-5 | PII masking (not full anonymisation), scope stated honestly | ✅ APPROVED |
| D-6 | Vercel platform coupling (Blob, Analytics) | ✅ APPROVED |
| D-7 | dbt in CI rather than at runtime | ✅ APPROVED |

D-1's approval is conditional on its mitigations shipping *with* the data layer, not after it: parameterised-only rule, CI grep gate, query-shape contract tests, N+1 count assertions. If those slip, D-1 reverts to an open decision.

---

## OQ-01 · Data residency → **India (`ap-south-1`)**

**Decision**: All primary data resides in India. Supabase project region `ap-south-1` (Mumbai).

This is the decision with the largest blast radius of the three. Four consequences, in order of how easily they get missed.

### 1. Vercel functions must be pinned to `bom1` — this is the one that bites

Supabase in Mumbai with serverless functions defaulting to `iad1` (Washington) puts a ~200–250 ms round trip on **every database query**. A request making four queries pays a second of latency before any work happens, and at 3 DAU most requests are already cold.

```json
// vercel.json
{ "regions": ["bom1"] }
```

Pin it in Phase 1, before anyone measures performance and concludes the raw-SQL layer is slow. Add a startup assertion that logs the function region and the database region together, so a mismatch is visible rather than inferred from a latency chart.

### 2. PII masking is now a compliance control, not just hygiene

Groq has no India region. Inference happens in the US, which means an agent turn is a **cross-border transfer of personal data** unless the personal data never leaves.

Under the DPDP Act 2023, cross-border transfer is permitted except to countries on a government-notified restricted list; the US is not currently on it. So this is legal today. But the posture matters: with masking working, no borrower name or account identifier crosses the border at all — only `PERSON_1`, amounts, and dates.

That reclassifies ARD v2.0.0 §13 from a good practice to **the control that keeps personal data inside India**, with three follow-on obligations:

- The e2e check `C1.11` (masked outbound / rehydrated inbound) becomes a compliance test, not a hygiene test. It fails the build; it does not warn.
- Every **new field** carrying a name or identifier must be added to `MASKED_FIELDS`. A field added without masking is a cross-border disclosure. Add a test that fails when a model gains a string field not explicitly classified as maskable or non-maskable.
- The honest limitation in §13 stands and must stay in the doc: masking is not anonymisation, and a distinctive amount-plus-date pair can still be re-identifying. Do not upgrade the claim just because the stakes rose.

If a customer ever requires no cross-border transfer at all, the answer is a self-hosted model — which the LiteLLM abstraction (D-4) keeps as a config change.

### 3. Third-party processors are still US-based

Grafana Cloud, Amplitude and Vercel Analytics all process outside India.

- **Amplitude** must carry no PII whatsoever (already `C1.10`). With that held, it processes behavioural events, not personal data.
- **Grafana** receives logs and traces. Log redaction is now load-bearing — a correlation ID is fine, a borrower name in a log line is a transfer. Add a log-scrubbing filter and a test.
- **Vercel Analytics** is cookieless and collects no personal data.

### 4. Latency to the user improves

An incidental benefit: SMB users in India now hit Mumbai rather than the US. The p95 target of ≤ 4s for an agent turn gets easier, not harder — the only US round trip left is Groq inference, which is the fast part.

**Backlog impact**: 4 tickets — region pinning, region assertion, log scrubbing, maskable-field classification test.

---

## OQ-02 · Audit retention → **7 years**

**Decision**: `proposed_mutations`, `agent_turns`, `reports` and `report_records` are retained for 7 years from creation.

This supersedes the 24-month recommendation in ARD v2.1.0 §10. Seven years is a regulatory-grade horizon consistent with Indian statutory bookkeeping periods, and it changes retention from a config value into an architectural requirement.

### Why 24 months was the wrong recommendation

I recommended 24 months on storage-growth grounds. That was the wrong axis. These tables hold the evidence of *who approved what change to a financial record*, and a retention period shorter than the statutory life of the underlying books makes the audit trail useless exactly when someone needs it.

### What 7 years requires that 24 months did not

**Tiered storage, because Postgres is the wrong home for year six.**

| Tier | Age | Where | Access |
|---|---|---|---|
| Hot | 0–12 months | Postgres, queryable | Normal app queries |
| Cold | 12 months – 7 years | Compressed JSONL in Blob, partitioned by month | Restore-on-demand |
| Purge | > 7 years | Deleted | — |

`proposed_mutations` stores full `before_state` and `after_state` JSONB per record per batch. It is the fastest-growing table in the system, and it grows without bound under an indefinite policy. Archival keeps the hot table small enough that the approvals queue stays fast in year five.

**A tested restore path.** Retention without retrieval is not retention. An archive nobody has restored from is a folder of files you *believe* contain something. The restore procedure gets a test that runs quarterly in CI against a synthetic archive.

**An index that survives archival.** A pointer table stays in Postgres for the full 7 years: `(batch_id, reference_id, operation, decided_by, decided_at, archive_path)`. So "who extended this loan in 2027" is answerable without restoring anything — only the full before/after payload needs a restore.

**An actual deletion job.** Without one, 7 years becomes indefinite by neglect, which is a different (and in privacy terms, worse) policy than the one being approved. The purge job is part of the decision, not a later cleanup.

**Backups are not the retention mechanism.** Supabase PITR is 7 days. It is a recovery tool. Conflating the two is how organisations discover in year four that they have 7 days of history.

### The tension worth writing down now

DPDP grants data principals a right to erasure. Statutory retention overrides that right for the retention period — but only for the records the statute covers.

Consequence: an erasure request must **not** be honoured by deleting rows from `proposed_mutations` or `report_records` inside the 7-year window. It also must not be silently ignored. The correct handling is documented refusal-with-reason, plus deletion of anything outside the statutory scope (agent chat transcripts, for instance, are arguably not books of account).

Nobody has asked yet. Write it down before someone does, while it is a design note rather than an incident.

**Backlog impact**: 5 tickets — tiering job, archive index table, restore procedure + quarterly test, purge job, erasure-request handling doc.

---

## OQ-03 · Agent authority ceiling → **viewer may invoke read-only tools**

**Decision**: A `viewer` may use the agent, restricted to the 7 read-only tools. Mutating tools remain `bookkeeper` and above.

Matches the ARD v2.1.0 §10 recommendation. No change to the design.

| Role | Tools | Can propose | Can approve |
|---|---|---|---|
| `viewer` | 7 read-only | ✗ | ✗ |
| `bookkeeper` | all 11 | ✓ | ✗ |
| `owner` | all 11 | ✓ | ✓ |

The `Composer` stays present for viewers. It is `RoleGate`-aware only in that a viewer's turn can never produce a `proposal` event — enforced by `required_role` on the `@tool` decorator, server-side, not by hiding the input.

Two things this makes true that are worth keeping:

- A viewer asking *"what's overdue?"* is the cheapest demonstration of the product's value, and the one most likely to convert a sceptical bookkeeper.
- Because a viewer's tool set is a strict subset, the role becomes a natural test fixture: any turn that produces a proposal under a viewer JWT is a `C7`/`unsafe-call` failure with an unambiguous cause.

---

## Design decisions — APPROVED 2026-09-08

| # | Decision | Outcome |
|---|---|---|
| 02 | Optimistic concurrency on inline edit | ✅ `If-Match` + `409` |
| 03 | Report async threshold | ✅ 100 records, frozen as a constant + fixture boundary |
| 04 | `revert` as a first-class endpoint | ✅ Yes — and **not** an agent tool |
| **05** | **Cursor pagination scope** | ✅ **Cursor on non-encrypted sort keys only.** With amounts now encrypted (§ below), that leaves `due_date`, `reference_id`, `created_at`. Encrypted-column sorts paginate in the app. |
| **08** | **`DueSoon`** | ✅ **Derived, never persisted.** `StatusEngine` keeps returning four values; a CHECK constraint blocks a `DueSoon` write. |
| **09** | **Encryption mechanism** | ✅ **AES-256-GCM + HMAC blind index, app-side sort** (ADR-2.3). Rejected: pgcrypto, full-disk-only, GCM-alone, deterministic-alone. |
| **10** | **Encryption scope** | ✅ **Expanded to all NPI** — see below |
| **11** | Blind index truncation | ✅ 16 bytes |
| — | `org_id` NOT NULL from M1a | ✅ Column stays even though RLS defers to M3 |
| — | "Delay database migrations" | ✅ Defer hosted work, keep the local schema |
| — | Encryption constraints on #05, dbt, agent masking | ✅ All accepted |

### OQ-04 · Encryption scope → **all NPI, not just identity**

**Decision**: extend encryption at rest from names and groups to **all financial values** — principal, interest, commission, TDS, CHQ, and rates — plus the JSONB audit snapshots that contain them.

**Basis**: a voluntary adoption of the GLBA/PIPEDA treatment of Nonpublic Personal Information, under which any information resulting from a transaction — loan balances, approved amounts, transaction terms — is protected.

> **State this accurately in the ARB submission.** GLBA binds US financial institutions; FinHive's users are Indian SMBs, so it does not legally apply. This is a *stricter-than-required baseline chosen deliberately*, which is a strength. Claiming a mandate that does not exist would be a finding.

Full scope, mechanism and consequences: **`mvp2_ard_v2.3.0.md` ADR-2.4**. Four things follow:

1. **No blind index on any amount — ever.** Loan amounts cluster on round numbers (₹10,000, ₹15,000, ₹20,000). A deterministic index over that distribution is reversible by frequency analysis without the key. Order-preserving encryption is worse — it leaks the full ranking. Amounts get randomised AES-GCM and no derived index. This belongs in the coding standards, not only in the ADR.
2. **dbt loses financial aggregation**, including the SQL assertion of MVP1's interest formula. Financial marts move to an app-layer materialization job. The "two independent enforcers" property from v2.0.0 is genuinely weakened; property-based testing narrows the gap without closing it.
3. **`amount >= 0` moves from a DB CHECK to the `Money` value object**, which becomes the sole guard and needs a test to match its new importance.
4. **Amounts to the LLM is now an open question** — see below.

---

## Encryption decisions — APPROVED 2026-09-08

| # | Question | Outcome |
|---|---|---|
| **12** | Amounts to the LLM | ✅ **Tokenise.** `₹45,000` → `AMOUNT_1`, rehydrated on the way out, exactly as names work. Tools decrypt and compute; **the agent narrates results it did not calculate**. Known cost: questions needing magnitude reasoning the tools did not pre-compute are unanswerable until a tool is added, and will surface as eval failures resembling capability gaps. |
| **13** | Encrypt `interest_rate` / `commission_rate`? | ✅ **No** — a percentage is not a balance and identifies no one. Derivation check below. |
| **14** | Encrypt `due_period` / `extension_period`? | ✅ **No** — small integers needed for date arithmetic and range queries. |
| — | NPI protection status | ✅ **Mandatory** — mandated by FinHive engineering policy, scope taken from GLBA/PIPEDA |
| — | dbt role shrink | ✅ Accepted |
| — | No derived index on amounts | ✅ **Hard rule** — CI-enforced and in the coding standards |

### Wording for the ARB submission

The obligation is mandatory and non-negotiable. Only the *wording* needs precision:

> GLBA binds US financial institutions; PIPEDA binds Canadian organisations. FinHive's current users are Indian SMBs, so neither statute reaches them today. The obligation is **self-imposed, internally binding, and a prerequisite for US or Canadian market entry**, where it becomes statutory.
>
> Write **"FinHive mandates GLBA-equivalent NPI protection."** True, binding, and a strength in front of a board.
> Not **"GLBA requires us to."** Checkable, false today — and disproving one claim invites scrutiny of every other claim in the document.

Nothing about the implementation changes. Everything in ADR-2.4 is mandatory either way.

### Derivation check — why plaintext rates are safe

`interest = (amount × rate × period) / 1200`. An attacker holding the database has `rate`, `period` and dates in plaintext; `amount` and every computed amount are ciphertext. Recovering `amount` needs **two** of the three terms and they have one. `tds` and `chq` derive from encrypted values and add nothing. **No solve path exists.**

A rate column leaks the *distribution of terms* across the book — that some loans carry 12% and others 18%. Commercially mild, identifies nobody. Acceptable.

> **Re-run this check before adding any plaintext column carrying a derived financial value.** A `total_repayable` helper in plaintext would immediately open a path back to `amount`. Encrypt new financial columns by default; make exceptions only after redoing this analysis.

---

## MVP1.1 pull-forward — **DECIDED 2026-09-22**

| # | Decision | Status |
|---|---|---|
| D-1a | SQLAlchemy over Postgres, sync — not raw SQL + asyncpg | ✅ **APPROVED** |
| D-15 | Encryption at rest mandatory in MVP1.1 | ✅ **APPROVED** |
| D-8 | M1.1 binds D-2, D-12, OQ-01; batch proposals; null due_date stays Overdue; M1.1 ahead of M1a/M1b/M2/M3 | ✅ **APPROVED** |
| D-12 | Amounts must not cross an LLM endpoint in cleartext | ✅ **CONFIRMED** |
| D-4a | OpenAI-compatible client via OpenRouter; model **qwen/qwen-2.5-72b-instruct** | ✅ **CLOSED 2026-09-22** |
| D-16 | Local Docker Postgres — **approved, DEFERRED to M1a**; SQLite carries the PoC | ✅ **APPROVED, DEFERRED** |
| OQ-01 | Cross-border narrowed to inference — **plus a new proposal**, see D-17 | ✅ **AMENDED** |
| D-17 | LLM emits parameterised SQL instead of calling tools | ❌ **REJECTED (2026-12-02)** |

### D-4a as approved — free-tier open-source endpoint, not Groq

The transport decision stands (OpenAI-compatible `/v1/chat/completions`, configured
by `base_url` / `model` / `api_key_env`; LiteLLM not adopted). **The provider
changes**: MVP1.1 targets a free-tier open-source endpoint — NVIDIA Build
(`build.nvidia.com`), DeepSeek, or OpenRouter — so that development *and* the
MVP1.1 demo both run at zero cost. Groq is no longer the default.

This costs nothing in design: the client is a `base_url` change by construction.

**Provider selected 2026-09-22: OpenRouter**, key in `ops/.env.local` as
`OPENROUTER_API_KEY`, $100 budget. Candidate models are open-weights first
(DeepSeek V3, Llama 3.3 70B, Qwen 2.5 72B, Mistral Small) — **not** `openai/gpt-4o`,
which is neither free-tier nor open-source and would contradict this decision.

**It raises the spike's priority to blocking.** Groq documents tool use with
parallel calling. OpenRouter's cheap and free tiers do **not** uniformly support
OpenAI-style `tools`, and where they do the fidelity varies by model. Seven tool
schemas built against an unverified endpoint is a week lost. The spike has moved
to **build-order row 14, immediately after the LLM client and before the tool
schemas it validates**, and D-4a stays conditional until it passes.

Tooling: `ops/probe_openrouter.py`, budget-capped (`--max-usd`, default 0.05).
Two stages — can the model emit a `tool_call` at all, then does it pick the right
tool with parseable arguments and chain `resolve_entity` before a name query.

**A model that calls a PROPOSE tool unprompted is disqualified**, whatever else it
scores: one that volunteers `extend_loan` in answer to a read-only question cannot
sit behind D-2. The probe flags this as UNSAFE.

If nothing passes, do not force it — the fallback is D-17, which needs its own
spike.

**GATE CLOSED 2026-09-22 — `qwen/qwen-2.5-72b-instruct`.** Total spend $0.0044.

| Model | Tool call | Stage 2 |
|---|---|---|
| `qwen/qwen-2.5-72b-instruct` | yes | **chosen** — called `get_current_context` on a date-relative query |
| `meta-llama/llama-3.3-70b-instruct` | yes | substituted `status='overdue'` for "this quarter" |
| `deepseek/deepseek-chat` | yes | returned prose on entity resolution |
| `mistralai/mistral-small-24b` | **404 — no tool support** | D-4a's premise, confirmed |

No model called a PROPOSE tool unprompted, so none is disqualified under D-2.

**Three findings, all of which would have shipped silently.** They are why the
spike moved ahead of the tool schemas rather than sitting at row 31.

1. **Unresolved slugs.** Both finalists called
   `query_loans(borrower_group='sharma group')` — the raw string — although
   `resolve_entity`'s description says *"Call this BEFORE querying by name"*.
   **Prompt instruction does not hold.** `query_loans` must structurally reject a
   group that is not a known slug. Otherwise the filter matches nothing and the
   agent reports "no loans found" with complete confidence (§5.2).

2. **Units — a 100× financial error.** Asked for "12%", both emitted `rate=0.12`,
   the ML convention. `InterestCalculator` divides by 1200 (12×100), so rate must
   be `12`. On a ₹150,000 loan over 3 months that turns **₹4,500 into ₹45**, and
   the model narrates the wrong figure confidently. Every numeric tool field now
   carries its unit in the description *and* a validating range.

3. **Semantic substitution.** Llama answered "what is due this quarter" with
   `status='overdue'` — a different question. Only visible because the probe
   prints arguments; the tool *name* alone looked correct.

The probe's own first version scored finding 1 as a PASS by accepting either
`resolve_entity` or `query_loans`. A test that accepts the failure it exists to
catch is worse than no test. Tightened to require `resolve_entity` and to print
arguments, which is what surfaced findings 2 and 3.

**Re-run 2026-09-25 (KCH-252, qwen only, three runs, $0.0039 in total):** findings 1 and 2
reproduced every time. The 7-schema stage-2 call costs $0.00037. qwen is on the paid tier,
so that is money, not quota.

The probe itself still had the same flaw one level down. It read tool names, never the
arguments or the turn, so `rate=0.12` scored OK on the live run. Reading the code shows
that llama's finding-3 answer would also have scored OK. So would a raw-name query sent in
the same turn as `resolve_entity`. The probe now marks the rate as WRONGARG, and marks a
`query_loans` issued before the result it depends on as a MISS.
`tests/unit/test_probe_openrouter.py` pins every case offline.

A range alone (`ge=0, le=100`) admits `0.12`, so KCH-235 now specifies a validator that
rejects `0 < rate < 1` [REVIEW REQUIRED: whether any annual rate below 1% is real]. The
model, its cost and its quirks are recorded in `data/settings.json['llm']`.

**Cost accounting on a free tier measures QUOTA, not money.** Reporting `$0.0000`
as if spend were being controlled is the failure mode; the observability plane
must show quota consumption, latency and throughput instead.

Consequence for `prices.json`: a free tier's price is zero, so the cost column
measures *quota consumption*, not money. Say so in the telemetry rather than
reporting `$0.0000` as if spend were being controlled.

### D-16 as approved — Postgres accepted, deferrable for the PoC

Approved, with an explicit escape: **if SQLAlchemy over SQLite is sufficient to
prove `Ask FinHive`, Postgres may be deferred.** D-15 is unaffected either way —
`finhive/db/encryption.py` imports only `cryptography` and encrypts equally well
against SQLite, so "encrypted at rest" does not depend on the backend.

What the deferral genuinely costs, so the choice is informed:

| | Postgres now | SQLite now, Postgres later |
|---|---|---|
| Phase 0 | 11 issues, 27 pt | ~5 issues, ~12 pt |
| Working tab | ~2 weeks later | ~2 weeks sooner |
| Migration 0001-0005 | applied now | rewritten for SQLite, or skipped |
| `org_id` scoping | real from day one | retrofitted after data exists |
| pgvector | available, unused | needs the move first |
| Real-data migration | one hop | two hops (SQLite→SQLite-encrypted→Postgres) |

The `org_id` row is the one that bites: retrofitting a NOT NULL tenant key onto a
populated table is materially worse than carrying it from the start, and it is
what makes the eventual MVP2 port and RLS possible.

**FORK RESOLVED 2026-09-22 — SQLite carries the PoC; Postgres defers to M1a.**

Operator: *"I am comfortable to have org_id be retrofitted because currently we
only have 1 user and the org_id shouldn't be too problematic to introduce when
postgresql migration happens."*

D-15 is unaffected: `encryption.py` imports only `cryptography`, so NPI is
encrypted at rest on SQLite exactly as it would be on Postgres.

Two consequences found while applying this, both in the deferral's favour:

1. **No migration machinery is needed for the PoC.** `session.py:23` builds the
   schema with `Base.metadata.create_all`, and test-data-first starts from an
   empty database — so adding `_ct` and blind-index columns to `models.py` is the
   whole job. Alembic stays unwired and `finhive/db/migrations.py` stays unused
   (it is asyncpg-only and could not have driven SQLite anyway).
2. **The real-data migration becomes two hops, not one.** Today's plaintext
   `loans.db` → encrypted SQLite (M1.1) → encrypted Postgres (M1a). The second
   hop is where `org_id` is retrofitted. Accepted.

Deferred to M1a: Docker Postgres, the 0002 schema port, migrations 0001–0005, and
the org/owner seed. Those Linear issues are re-milestoned, not closed — the
Postgres work is postponed, never cancelled, and migrations 0001–0005 remain the
target schema.

### D-17 — LLM emits parameterised SQL instead of calling tools ❌

> **REJECTED (2026-12-02).** The model never writes SQL, and there is no spike.
> Four reasons, each in the tradeoffs below: (1) SQL returns rows, so it breaks the
> projection rule; (2) encrypted columns cannot be filtered in SQL; (3) SQL has many
> right answers, so it is hard to evaluate; (4) a missing `is_active` filter quietly
> includes archived loans. The proposal text below is kept as the record. The
> "spike" wording in it, and in the 2026-09-22 sequencing note and the fallback line
> in D-4a, is superseded by this rejection.

**Proposed by the operator.** Rather than seven tool schemas, the model returns a
structured SQL statement with named placeholders; the application layer substitutes
real values and executes it locally against the database.

The obvious objection does not apply: because the model emits
`WHERE borrower_group = :group` and never the slug itself, **no cleartext crosses
the endpoint** and D-12 holds. It also removes tool-schema maintenance entirely,
and the model never gets database access — the app does.

Real tradeoffs, which were the case for a spike and are now the case for rejecting it:

- **Breaks the projection rule.** SQL returns rows. A tool returning
  `{count, total_amount, ref_ids[]}` cannot leak a name it was never given; a
  `SELECT *` pulls encrypted columns back to be decrypted in bulk.
- **Encrypted columns cannot be filtered in SQL.** `borrower_name_ct` is
  ciphertext with a random IV — `WHERE borrower_name = :name` cannot work.
  Model-authored SQL must be restricted to the blind-index columns and the
  plaintext ones, which is a non-obvious constraint to express in a prompt.
- **Harder to evaluate.** "Did it call `resolve_entity` before `query_loans`?" has
  one right answer. "Is this SQL correct?" has many, and equivalence checking is
  its own problem.
- **Silent wrongness.** A model-authored `WHERE` missing `is_active = true`
  quietly includes archived loans. A typed tool argument cannot omit a field the
  schema requires.

**Measure, do not assume** — the operator's own framing (superseded: rejected without a spike, 2026-12-02). The spike that was proposed: the same ten
fixture questions through both designs, comparing `context_precision`,
answer correctness, token cost and latency. Run it before committing to seven tool
schemas, since that is the expensive half to undo.

### Superseded proposal record

Raised by the MVP1.1 plan review (`docs/MVP1_1_ASK_FINHIVE.md`). The plan pulls
the Ask FinHive agent and the proposal path forward onto the MVP1 desktop app,
ahead of M1a. Two approved decisions are affected and one new scope decision is
needed. **Nothing has been built on either side of D-4** (`grep -rn litellm\|openai
src/ finhive/` → 0), so the cost of D-4a is governance only.

| # | Decision | Status |
|---|---|---|
| D-4a | LLM transport is an OpenAI-compatible client; LiteLLM not adopted | ⏳ PROPOSED |
| D-8 | MVP1.1 scope binds D-2, Decision 12 and OQ-01 from day one | ⏳ PROPOSED |
| D-1a | MVP1.1 uses SQLAlchemy over Postgres, sync — not raw SQL + asyncpg | ⏳ PROPOSED |
| D-15 | Encryption at rest is mandatory **in MVP1.1**, not deferred to M1a | ⏳ PROPOSED |
| D-16 | Local Docker Postgres (`pgvector/pgvector:pg16`) replaces Supabase for M1.1 | ⏳ PROPOSED |
| D-12 (existing) | Binds MVP1.1. Supersedes the OQ-01 line "amounts cross" (`:47`) | ⏳ confirm |
| OQ-01 | **Amended** — data at rest is now local; only inference crosses | ⏳ PROPOSED |

### D-1a — amends D-1 for the MVP1.1 runtime

D-1 chose raw SQL over an ORM for the **MVP2 web backend**, with four mitigations.
MVP1.1 is the existing PySide6 desktop app, so it uses **SQLAlchemy 2.0 against
Postgres, synchronously**.

Adopting `finhive/`'s raw-SQL + asyncpg stack here would make every use case async,
force the Qt worker to host an event loop, and invalidate 161 passing tests — for
no user-visible gain on a single-user desktop app. D-1's reasoning was about a
hosted multi-tenant API; it does not transfer to this runtime.

**D-1's four mitigations still bind**, restated for the ORM: parameterised-only
(SQLAlchemy Core/ORM constructs, never string-built SQL), the CI grep gate stays,
query-shape contract tests stay, N+1 count assertions stay.

Consequence accepted: `loan_manager/` (SQLAlchemy) and `finhive/` (raw SQL) coexist
until the MVP2 port. That is two data-access styles in one repo — tolerable only
because the boundary is a whole application, not a layer, and because MVP1.1's
port-forward contract keeps `application/agent/` free of both.

### D-15 — encryption at rest is mandatory in MVP1.1

The operator's requirement: data cannot be left plaintext at rest. Encryption moves
from M1a into M1.1, and MVP1.1 is not shippable without it.

Scope is exactly what migrations 0003 and 0004 already implement — no new crypto
design. That is **nine columns**, across `loans`, `loan_history` **and**
`report_records`:

| | Columns |
|---|---|
| Identity | `borrower_name`, `borrower_group`, `depositor_name`, `depositor_group` |
| Principal | `amount` |
| **Derived financial** | `interest_amount`, `commission_amount`, `tds_amount`, `chq_amount` |

All become `_ct BYTEA` with `key_version`; identity columns additionally get an HMAC
blind index. Applied at the repository boundary only — three repositories touch
encrypted tables (loan, history, report) and must be done together, since 0003 makes
those columns `NOT NULL`.

**The derived four are not optional.** `interest_rate` and `extension_period` stay
plaintext by Decisions 13 and 14, so a plaintext `interest_amount` solves for the
principal: `amount = interest × 1200 / (rate × months)`. Leaving any one of them in
clear re-opens the path ADR-2.4 closed, and is exactly the case the derivation check
at the end of this document exists to catch.

**Master key location is INTERIM.** `FINHIVE_KEY_VERSION` + `FINHIVE_MASTER_KEY_V<n>`
from `ops/.env.local`, behind `keys.py`. Stated plainly: the key sits beside the ciphertext, so this
defends a stolen backup or a synced folder and **not** an attacker with read access
to the home directory. Written trigger to move to the OS keychain: a second user,
any hosted deployment, or the database file leaving this machine.

Consequence, already priced: `amount_ct` cannot be `SUM()`ed, so every total is
app-layer decrypt-then-aggregate (KCH-105). Ciphertext cannot be pattern-matched,
so fuzzy borrower matching leaves SQL and becomes `EntityResolver` over an
in-memory decrypted index.

### D-16 — local Docker Postgres replaces Supabase for MVP1.1

`pgvector/pgvector:pg16` in `docker-compose.yml`, extension available but not
enabled. Reasons: no hosting bill at single-user scale, no Supabase dependency, and
`CREATE EXTENSION vector` stays a one-line migration if retrieval ever needs it.

Follows: `seed_service_account.py` is de-Supabased (locally generated owner UUID,
no `SUPABASE_SERVICE_ROLE_KEY`); `run_local_mac.sh:146-159` and the Windows script
stop assuming the Supabase CLI on port 54322; **KCH-107 "Implement Supabase Auth
flow in React" must not be built as written**. No login screen in M1.1 — a
credential check inside a process the user fully controls protects nobody.

### OQ-01 amended — the transfer is now inference-only

OQ-01 recorded that Groq has no India region, so an agent turn is a cross-border
transfer unless personal data never leaves, and pointed at Supabase `ap-south-1`
for residency.

Under D-16 the database is local, so **data at rest no longer crosses a border at
all** and the `ap-south-1` provisioning is moot for M1.1. What remains is Groq
**inference**. Tokenisation is therefore still mandatory — for a narrower and more
precise reason than the ARB previously recorded: it is the only control left on the
one path that still leaves the machine.

### D-4a — amends D-4's transport clause

LLM transport for MVP1.1 and, unless M2 shows a need only LiteLLM meets, for MVP2
is an OpenAI-compatible `/v1/chat/completions` client configured by `base_url`,
`model`, `api_key_env`. LiteLLM is not adopted.

**D-4 intent preserved:** Groq primary; provider swap is config. The self-hosted
exit that OQ-01 relies on survives as `base_url` + server launch flags + model
family: vLLM requires `--enable-auto-tool-choice --tool-call-parser <family>`;
Ollama's `/v1` supports `tools` only on tool-capable tags. Transport portability
is config; **tool-call fidelity is per-server and is verified, not assumed** — the
spike (M1.1 issue 18) must pass suite E2 against Groq and one non-Groq target
before D-4 is marked superseded.

**Cost accepted:** provider quirks (plan §3.3) and the price table (JSON,
hash-versioned as `finhive.eval.price_version`) become FinHive-maintained,
replacing `litellm.completion_cost`. Per-tool model routing (ARD Gotcha 5) is a
`model` argument on `complete()`.

**Queue effects:** re-scope KCH-153 → "OpenAI-compatible client, ported to
`AsyncOpenAI`/httpx at M2"; KCH-169 cost source → price table; KCH-155's
"resolve_entity is RAG-backed" → stdlib difflib in 1.1, and E1 recall@1 ≥ 0.95 on
the seed fixture **cancels** KCH-161 (pgvector), < 0.95 reinstates it. Client
library choice is coupled to the M2 port — `openai` SDK now → `AsyncOpenAI` free
later; `urllib` now → rewrite to httpx at M2 — decide once, in the client issue.

### D-8 — MVP1.1 scope

MVP1.1 binds D-2 (human approval), Decision 12 (tokenised amounts) and OQ-01
(no personal data leaves) from day one:

- Amounts **and** known entity names are tokenised before any LLM call. The
  user's typed prompt is passed through the local resolver *before* the first
  model call and known names are substituted — a typed "sharma" must not cross
  to a US endpoint in clear. Egress eval: recorded outbound bodies contain zero
  fixture names or amounts.
- Proposals are batches. MVP1.1 reuses `reports → report_records`; this shape is
  the spec for migration 0006 (0005 as merged cannot apply unchanged:
  `organizations` vs `orgs`, `loan_id UUID` vs `BIGINT`, no `batch_id`).
- Null `due_date` stays **Overdue** (`REQUIREMENTS.md:162`, `status_engine.py:22`).
  The plan's §2.3 reversal is rejected; the hazard is handled in `query_loans`
  (`days_overdue=None`, excluded from day sums, included in the count).
- Deliberate queue reorder: M1.1 ahead of remaining M1a (KCH-81, 99, 100–108,
  110–114). KCH-188 and KCH-191 are M3 today; their logic lands in M1.1 —
  recorded here as a milestone crossing.

### Still open after the 2026-09-22 decisions

- **D-4a** — approved, but conditional on evidence: suite E2 must pass on the
  chosen free-tier provider. Tool-calling is not guaranteed there. Until then the
  transport is decided and the *provider* is not.
- ~~D-16 — the Postgres-now vs SQLite-now fork is unchosen.~~ **Resolved
  2026-09-22: SQLite now, Postgres deferred to M1a. org_id retrofit accepted.**
- **D-4a** — provider is OpenRouter; the winning MODEL is still unknown until
  `ops/probe_openrouter.py` runs. That probe is the gate.
- **D-17** — **sequenced 2026-09-22: spike AFTER the tool path works**, against
  the same fixture questions, so there is a measured baseline to compare rather
  than two unproven designs. The D-4a result sharpens the question: both
  finalists guessed `rate=0.12` inside a *typed* schema. Free-form SQL has no
  schema to validate against at all, and encrypted columns cannot be filtered in
  SQL under any circumstances. D-17 must clear a higher bar than it looked.
- ~~D-8 — operator sign-off on the queue reorder.~~ **Approved 2026-09-22.**
  > **D-8's original second clause is superseded by D-15.** It read: "binding
  > Decision 12 to a desktop app that has no encryption at rest — the tokeniser
  > protects egress only; `loans.db` stays plaintext until M1a." That is no longer
  > true and must not be approved as written. Under D-15 MVP1.1 encrypts at rest,
  > and the tokeniser is the **egress** control rather than the only control.
- D-8's M1a list is likewise pre-pivot. "Remaining M1a" is now KCH-81, 101–104,
  106–113. KCH-99, 100, 105 and 114 are re-milestoned into M1.1.

### Recorded for a later MVP — deferred by decision, not open

These are not open questions. They are decisions already made *against* doing the
work now, written down so the trigger is recognised rather than rediscovered.

- **Columnar storage with per-column decryption.** KCH-227 encrypts NPI at the
  repository boundary and accepts a **full-table decrypt** on the read paths that
  a row-oriented encrypted store cannot answer any other way — `get_unique_values`
  decrypts every row to list distinct borrower groups, and LoanTotals (KCH-119)
  sums over decrypted rows. At the current single user's ~19 loans this is
  microseconds and anything cleverer is unjustified spend.

  When more users onboard and these paths serve analytics rather than a dropdown,
  the pattern to evaluate is **Parquet with modular (per-column) encryption**:
  each column chunk encrypted under its own derived key, so a query over `amount`
  and `due_date` decrypts two column chunks instead of every row. Column metadata
  stays readable for predicate pushdown; values stay encrypted. `pyarrow` supports
  this directly.

  Two wrong turns to avoid when it is time: encrypting the Parquet file as a
  single blob (the row-oriented problem again, with extra steps), and deriving
  per-column keys ad hoc instead of from the existing `KeyRing` (rotation then has
  as many code paths as columns, and the missed one holds unreadable ciphertext).

  **Trigger**: more than one user, or a read path that decrypts materially more
  rows than it returns. Tracked on **KCH-214**, where the mart's storage format is
  chosen; KCH-119 records the same trigger for totals.

---

---

## Loan Manager API track — DECIDED 2026-12-01

### D-18 — model routing: GPT first, the home box first once it serves, GPT as the fallback

**Decision.**
1. Until the home box serves, OpenRouter's GPT models answer: `gpt-6-luna` by default, GPT-6.1 Sol as the step-up. There is no GPT-6 Terra: Terra was a GPT-5.6 tier.
2. Once the box serves, the local model answers first, and GPT is the fallback on a timeout, an unavailable server or an unparsable response.
3. A settings switch, `llm.allow_cloud`, turns every cloud route off.
4. Every answer from a cloud route is labelled as such in the trace and in the tab.

**Amends** the checkpoint draft of D-18, section 5 ("no automatic fallback, nothing goes to a third party"). The owner reversed it. **Keeps** D-4a: one OpenAI-compatible client, with the provider set by `base_url`.

**Masking is the control (D-12 widened).** Names and amounts are tokenised before **any** model call: the local model, the cloud models and the judge. A `MaskingGate` runs in front of every route. A failed check sends nothing, never falls back, and ends the turn as `BLOCKED_PLAINTEXT`. Traces export tokenised text only.

**Follows.** OQ-01's transfer narrows again. Under D-16, only inference left the machine. Under D-18, only *masked* inference leaves it, and only while cloud routes are on.

### D-19 — the Loan Manager API, and MVP2 in the same track

**Scope.** One track takes in:
- the HTTP API for every functional requirement (`API_ENDPOINT_PLAN.md`: 58 requirement lines, 32 endpoints);
- all of MVP2, re-planned against this entry (`MVP2_BACKLOG_RECONCILIATION.md`: 147 rows; 39 keep, 39 rewrite, 62 defer, 7 drop).

This un-pauses MVP2, which was paused after KCH-109.

| # | Area | Decision | Supersedes or amends |
|---|---|---|---|
| 1 | Framework | FastAPI with Pydantic v2. OpenAPI is generated from the code and snapshot-tested. Conventions: `API_CONVENTIONS.md`. | Keeps KCH-102's FastAPI choice |
| 2 | Placement | The API is a presentation layer inside `loan_manager` (`loan_manager/api/`), next to PySide6, and calls the existing use cases through the existing `Container`. No business rule lives in a route. | Defers M1a "Lift MVP1 domain layer" into `finhive/`. The lift is a later, separate decision. |
| 3 | First client | The PySide6 desktop app becomes the first API client. The React web app is parked until after the hosted phase. | Re-orders MVP2's web-first plan |
| 4 | Local phase | The launcher starts the API on `127.0.0.1:8765`. The ledger stays SQLite, and only the API writes it. | **Amends D-16**: local Docker Postgres becomes the test lane only, not the ledger |
| 5 | Hosted phase | Vercel (Mumbai functions) and Supabase Postgres in `ap-south-1` (OQ-01). The real ledger moves last, after weeks on demo data. | Keeps D-6. Revives Supabase for the hosted phase only. |
| 6 | Keys | Local: unchanged. Hosted: the master key is a Vercel sensitive environment variable, never stored in Supabase, with a sealed escrow copy on the home box (OpenBao). | Extends ADR-2.3 |
| 7 | Identity | One `IdentityProvider` interface. A **local** provider now (three accounts, argon2id hashes, Supabase-shaped tokens). Supabase Auth later, switched on by configuration alone. Roles live in the app's own `memberships` table and come back from `/api/me`. | See the conflict note below |
| 8 | Roles | owner, bookkeeper, viewer. Ask FinHive follows OQ-03: viewer 7 read-only tools, bookkeeper all 11 (can propose), owner all 11 plus approval. Screens and approvals follow ARD v2.1.0 section 8. The server enforces every rule. | Keeps OQ-03 |
| 9 | Approval | Bulk extends, and import rows that replace a loan, go to the approval queue (`202`). A single create, edit, delete or extend goes straight through, with an `If-Match` check. | Narrows ARD v2.1.0's "every bulk write is a proposal" |
| 10 | Agent | The hand-written loop becomes a LangGraph graph: fixed nodes, a step budget, and no LangGraph checkpointer. History stays in the encrypted agent-turn store. | Rewrites KCH-156 |
| 11 | Judge | Laya (`convaiinnovations/laya`, Apache 2.0) judges each tool step on masked text, locally. It runs in shadow mode first, and becomes a live gate once its verdicts agree with the evals. | Builds on checkpoint slices 7 and 8 |
| 12 | Evals and traces | Arize AX, US region, masked spans only, plus a test that scans the exported spans. Evals run on the demo ledger only, on demand. PR CI stays offline, with recorded replies. | New |
| 13 | Persistence | The SQLAlchemy ORM and Alembic, as built. | Confirms D-1a. Drops KCH-101 and KCH-116 (raw SQL, asyncpg). |
| 14 | Tracking | Linear for milestones and epics only. GitHub Issues for tasks. Branches are `feat/gh-<n>-<slug>`, and PRs say "Closes #N" and link the Linear epic. | Amends the build-issue skill and CLAUDE.md (the owner edits `.claude/skills/`) |
| 15 | Testing | Desktop end-to-end with pytest-qt. Playwright for the web app later. CI: PRs on Linux; Windows nightly, with a clean-machine launcher check; macOS on demand. | Extends the e2e-testing skill |
| 16 | Delivery | Parallel lanes, 4 at a time. Each lane has its own clone, branch and PR. Shared interfaces are fixed first (`wave-0/contracts/`). Sonnet builds every lane. Lanes that touch sign-in, model egress or traces get one Opus review. | Amends "no parallel agents unless the owner asks": the owner asked |

**Added in the grilling rounds of 2026-12-01 (all settled by the owner):**

| # | Area | Decision |
|---|---|---|
| 17 | Spending | OpenRouter capped at **$5 a month**: a credit limit on the key and `llm.monthly_cap_usd` in settings, a warning at 80%, cloud routes off at 100%. **Amended 2026-12-03 (Q21): see below.** |
| 18 | Agent metrics | Per turn: latency at **p50, p95 and p99** (turn, each model call, each tool call); steps, tokens, fallback rate, outcome mix; cost in USD per turn and month to date; groundedness (every fact from a tool result) plus Laya verdicts; accuracy on the fixed eval set plus the thumbs-up rate; approvals: share of agent proposals approved with no owner edit, beside approved-after-edit and rejected. |
| 19 | App metrics | Per endpoint and per use case: latency p50, p95, p99; requests per minute; failure rate = 5xx and unhandled errors over all requests (4xx counted separately). |
| 20 | Metrics plumbing | OpenTelemetry in the code. Quality metrics to Arize. Operational metrics to a local metrics table (no names or amounts) shown in a new desktop **Health** view. Grafana reads the same data in the hosted phase. Raw events kept 90 days, daily totals indefinitely. The only alert at first is the cost warning; latency and failure targets are set after two weeks of data. |
| 21 | Owner edits | Each agent-proposed report records whether the owner changed any line before approval (a migration: one Opus review). |
| 22 | dbt | **dbt stays, as the migrations' contract**: model contracts on every table (names, types, not-null, unique, relationships, accepted values), run in CI on the Postgres test lane after every migration. Marts use counts and statuses only, never amounts (OQ-04). `GET /api/admin/dbt/status` returns in wave 3 (33 endpoints). |
| 23 | Security coverage | OWASP Top 10 for LLM Applications 2026, OWASP Top 10 for Agentic Applications 2026 and OWASP API Security Top 10 2023: every item has a test or a written reason in `docs/SECURITY_AND_LEARNINGS.md`, checked in CI. The web Top 10 applies to the web app. The security suite gets one Opus review. |
| 24 | Evals | About 50 cases on the demo ledger: 30 everyday questions across every tool and both agent roles, plus at least one case per applicable OWASP item. The owner reviews them before they become the baseline. `MAX_STEPS` stays 6. |
| 25 | Tools by role | The desktop's 10 tools are the basis: viewer gets the 6 READ tools, bookkeeper and owner all 10. `list_reports`, `search_help` and `generate_report` only if asked for. |
| 26 | Backlog | KCH-78 to KCH-109: the 19 with commits marked done (confirm in Linear), the 13 without marked not built. The orchestrator and `run_builder.sh` rows dropped; the monorepo scaffold done. Amplitude dropped. Retrieval (KCH-159, KCH-161) after the hosted phase. KCH-190's server-side tests move to lanes F and G. Feedback notes stay local unless they pass the masking gate. Only the three fixed accounts in the local phase. RLS on Supabase in wave 5. |
| 27 | New lanes | H: the View-tab edit bug. I: metrics store, use-case timer, Health view (endpoint timing in wave 2). J: dbt contracts. K: OWASP coverage and the API's cross-cutting security tests. Wave 4 adds three desktop tasks: sign-in screen, role-aware tabs, approvals by role. |
| 28 | Course learnings | The Problem-First AI principles and lessons apply to every lane (`docs/SECURITY_AND_LEARNINGS.md`). Recommendation to the owner: close D-17 (the model writes SQL) as rejected, because it breaks "typed verbs, never a query language". |

**Amended (2026-12-03, Q21): D-19 item 17.** The owner's OpenRouter key has **no credit limit** for now, so the app's caps are the only spending control, and every path to OpenRouter must go through them. This replaces "a credit limit on the key". The owner accepts about 50 calls a day for building, testing and client demos; a dedicated key, with its own limit, comes after he agrees usage numbers with the client.
- **Daily call cap.** `llm.daily_call_cap` (default 50) counts every request sent to OpenRouter, a fallback to the step-up model included. A call is counted before it is sent, in the same spend file and under the same write lock as the monthly reservation, so the cap holds across the desktop and the API (two processes). **Where the caps count (Q38, 2026-12-03):** in one spend file per API key, outside every ledger, not per ledger file. The file is named by a short SHA-256 fingerprint of the key (never the key), and lives in a per-user folder outside the repo and `DATA_DIR` (macOS `~/Library/Application Support/FinHive/spend`, Windows `%LOCALAPPDATA%\FinHive\spend`, else `~/.local/state/finhive/spend`; `FINHIVE_SPEND_DIR` overrides it, and tests always do). The desktop, the API, demo runs and live evals on one key share one monthly total and one daily count, whichever ledger or `FINHIVE_DATA_DIR` they use. The ledger's `spend_ledger` table (Alembic 0004) stays, unused; dropping it is wave 3 debt. Every enabled cloud route must use the same key, or the router is refused (config error). The live tests, the cassette recorder and the live eval all send through `build_router`; live tests also need `FINHIVE_LIVE_TESTS=1`; `ops/probe_openrouter.py` is retired (review B1, 2026-12-04). The hosted phase (wave 5) decides its own store. The day resets at midnight IST (Asia/Kolkata), by the app's clock. A local route (the home box, later) is never counted.
- **At the cap** a cloud route refuses and sends nothing. The turn ends as `daily_cap_reached`, and the Ask FinHive tab shows "Daily limit reached (50 calls). It resets at midnight IST." Each hit is recorded as a metric event (a count, nothing else).
- **Unchanged:** the $5 monthly cap, `llm.monthly_cap_usd`, its warning at 80% and its stop at 100%.
- **Live evals go through both caps** (Q22). `tests.evals.draft_set --live` sends through the same metered router as the app, so an eval run counts against both caps (in the key's spend file, never in a ledger; there is no `--ledger` option) and stops cleanly at either. The live baseline (about 99 calls) runs as three batches of at most about 40 calls, on three days, then merges.
- Built in wave 2b, lane C, with one Opus review (model egress).

**Conflict (2026-12-01): D-16 versus D-19 item 7.** D-16 said "No login screen in M1.1: a credential check inside a process the user fully controls protects nobody." That remains true of the local provider. On the owner's own machine, a password does not stop the owner. D-19 adds local accounts anyway, for two reasons:
- role behaviour (what a viewer or a bookkeeper may do) must be built and tested before the hosted phase;
- the same code path must work unchanged when Supabase arrives.

The security boundary is the hosted phase, not the local passwords. The sign-in screen must not claim otherwise.

**Open, to settle in the reconciliation review** (from `MVP2_BACKLOG_RECONCILIATION.md`, Open doubts):
- the built state of KCH-78 to KCH-109;
- whether Grafana, Amplitude and dbt survive next to Arize;
- whether hosted Postgres keeps row-level security as well as the server-side role checks;
- the PySide6 equivalents of the deferred React rows;
- the agent tool count: 10 in the checkpoint, 11 in OQ-03.

---

## Change history

| Date | Change |
|---|---|
| 2026-09-07 | D-1 … D-7 approved. OQ-01 India / `ap-south-1`. OQ-02 7-year retention (supersedes 24-month recommendation). OQ-03 viewer read-only agent. |
| 2026-09-08 | Decisions 02–05, 08–11 approved. OQ-04 encryption scope expanded to all NPI. Decisions 12–14: tokenise amounts to the LLM; rates and periods stay plaintext. NPI protection confirmed mandatory under FinHive policy. All architectural decisions closed. |
| 2026-09-21 | **Reopened.** MVP1.1 pull-forward proposed D-4a (OpenAI-compatible client, no LiteLLM) and D-8 (M1.1 scope: tokenise names + amounts from day one, proposals as batches, null due_date stays Overdue, M1.1 ahead of M1a). Decision 12 confirmed binding on MVP1.1. Awaiting approval. |
| 2026-09-22 | **DECIDED.** D-1a, D-15, D-8 approved; D-12 confirmed. D-4a approved but **modified**: provider is a free-tier open-source endpoint (NVIDIA Build / DeepSeek / OpenRouter), not Groq — dev and demo both at zero cost; the tool-calling spike becomes blocking and moves ahead of the tool work. D-16 approved but **deferrable**: SQLite may carry the PoC, since encryption is backend-independent. OQ-01 amended, plus new **D-17** (model emits parameterised SQL instead of tool calls) — spike before commitment. |
| 2026-09-22 | **Postgres pivot proposed.** Operator interview added D-1a (SQLAlchemy over Postgres, sync — D-1's raw-SQL choice scoped to the MVP2 web backend), D-15 (encryption at rest mandatory in M1.1; master key interim in env), D-16 (local Docker `pgvector/pgvector:pg16` replaces Supabase). OQ-01 amended: data at rest is local, so only Groq inference crosses. M1a's encryption and schema scope absorbed into M1.1; KCH-99/100/105/114 re-milestoned. Awaiting approval. |
| 2026-09-22 | **KCH-229 folded into KCH-227.** Encrypting the identity columns breaks `ilike` and `distinct` the moment it lands, so the blind index is not a follow-up — the two are one unit of work. Full-table decrypt accepted for `get_unique_values` at current scale; the columnar/Parquet successor recorded above and on KCH-214. |
| 2026-12-01 | **DECIDED.** D-18 recorded as amended: GPT first, then the home box first with GPT as fallback; masking before any model, the judge included. D-19: the Loan Manager API (FastAPI, inside `loan_manager`) and all of MVP2 in one track. Desktop first, local phase on SQLite, hosted phase on Vercel and Supabase `ap-south-1`. Configurable identity with `memberships` roles. LangGraph, a Laya shadow judge, Arize AX. GitHub Issues for tasks. Parallel lanes. Amends D-16 (Docker Postgres becomes the test lane only). |
| 2026-12-02 | **D-17 REJECTED.** The model never writes SQL: SQL returns rows and breaks the projection rule; encrypted columns cannot be filtered in SQL; SQL has many right answers, so it is hard to evaluate; a missing `is_active` filter quietly includes archived loans. No spike. Status changed from SPIKE FIRST. No other decision changed. |
| 2026-12-03 | **D-19 item 17 amended (Q21).** The OpenRouter key has no credit limit, so the app's caps are the only spending control: `llm.daily_call_cap` (default 50 calls a day, reset at midnight IST, counted before each request through the spend ledger) beside the unchanged $5 monthly cap. Live evals go through both caps (Q22). **Q38 (same day):** both caps count in one spend file per API key, outside every ledger, so every process on the key shares one count. No other decision changed. |
