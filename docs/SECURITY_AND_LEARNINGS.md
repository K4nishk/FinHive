# Problem-First AI learnings and OWASP coverage for FinHive

| Field | Value |
|---|---|
| Status | **Decided** 2026-12-01 (ARB D-19 items 23 and 28). |
| Sources | The owner's second brain: `problem_first_ai/takeaways/learnings.md` (11 lessons, 13 findings, 10 principles), `problem_first_ai/takeaways/playbook.md`, and the wiki pages on product evals, LLM evaluation, LLM tracing, guardrails, tool design, output contracts, LangGraph state graphs and LLM application security. OWASP GenAI LLM Top 10 **2026** and OWASP Top 10 for **Agentic** Applications **2026** (PDFs in the owner's `raw/assets/`, ingested 2026-10-23). OWASP API Security Top 10 (2023). |
| Owner of the coverage table | Lane K. CI checks that every item below has a test or a written reason. |

## In one minute

**What it is.** The course's rules for building agents, applied to Ask FinHive and the API. Every OWASP item from three lists has a FinHive control and a test, or a written reason it does not apply yet.

**In plain words.** The course taught one habit: each time the model gets a new key, put a lock in code, not a note in the prompt. This page is the key ring. For each key it says which lock FinHive has, and which test proves the lock holds.

**The direct answer.** Most locks already exist in the desktop agent: masked names and amounts, typed tools, propose-never-writes, a step budget, the grounding check. The track adds sign-in and roles, the model router's masking gate and spending cap, traces, the Laya judge, and the API's security tests.

**Takeaway.** Lanes E, F, G and K build against this page. A PR that adds an agent or API capability updates the coverage table in the same PR.

## The course's 10 principles, in FinHive

| # | Principle (learnings §5) | FinHive today | What the track adds | Lane |
|---|---|---|---|---|
| 1 | Put the boundary in code. A prompt is a request, not a control. | Tokeniser, `MAX_STEPS = 6`, READ turns never offered PROPOSE tools | `MaskingGate` before every model call; `require()` role check in every route and tool | F, E |
| 2 | Never let one context hold untrusted input and a durable write. | PROPOSE tools never write: a proposal waits for approval (ARB D-2). Tool results are wrapped as untrusted. | Keep it. No memory-write tool. | F |
| 3 | Identity comes from authentication, never from the model. | Single user | `Principal` from the token plus `memberships`. No tool argument carries a user or a role. | E, F |
| 4 | Give tools typed verbs, never a query language. | Pydantic argument models on every tool | **Recommend closing ARB D-17 ("LLM emits parameterised SQL") as rejected.** It breaks this principle. | owner |
| 5 | Pin what you discover. | Tool definitions in code | Pin LangGraph, OpenInference, Laya (model revision hash) and the OpenRouter model ids | F, G, K |
| 6 | Keep budgets in code. | `MAX_STEPS = 6`, a rejection budget, a conversation token budget | The $5 monthly cap; per-turn timeouts; loop detection by call hash | F |
| 7 | Fail closed, and loudly. | `BLOCKED_PLAINTEXT` when masking fails; start-up refuses a missing key | Cloud routes off when the cap is reached; the tab says why | F |
| 8 | Evidence over appearance. Trust the trace, not the answer. | Grounding check against tool results | Traces in Arize; evals score tool calls and arguments, not only answers | G |
| 9 | Defence in depth. | Encryption at rest, approval gate | Server role checks plus row-level security in the hosted phase | E, wave 5 |
| 10 | Measure what a defence costs. | — | Laya in shadow mode first; the ordinary-case score reported next to the attack success rate | G |

## Lessons that change how the lanes build

- **Output contracts (L1, output-contracts page).** Every place code reads model output has a schema and a code check: tool arguments (exists), the router's parsed completion (exists), the judge's typed answers (lane G). The answer text is checked by the grounding node, not trusted.
- **Evals from your own failures (product-evals page).** Read real traces first, name each failure, write one check per failure, and calibrate any judge against the owner's labels. Laya's verdicts are compared with owner labels before Laya becomes a gate. Known failures are exact-match regression cases.
- **Measure four numbers properly (LLM evaluation page).** Quality, tail latency (p50, p95, p99), throughput and cost. Match the final answer, not the raw text.
- **Tracing (LLM tracing page).** Register the tracer before any model client is created, or early calls go untraced. Flush the exporter before the desktop app exits, or the last turn is lost.
- **Tool design (tool-design page).** Each tool says when *not* to use it. Errors say whether to retry (transient) or stop (terminal). PROPOSE tools take an idempotency key, so a retried call cannot queue a second proposal. The graph, not the model, owns retries and loop detection.
- **LangGraph (state-graphs page).** Return partial state updates, never mutate state. Give list keys a reducer. Two edges out of one node run both in parallel, so the graph has one edge per decision.
- **Evidence beats appearance (L11).** An eval that only reads the final answer misses a turn that reached it by the wrong tool calls.

## OWASP coverage

**Status:** *exists* = in the code today. *lane X* = built by that lane. *N/A* = does not apply yet, with the reason; revisit when the reason changes.

### OWASP Top 10 for LLM Applications 2026 (Ask FinHive)

| Item | Where FinHive is exposed | Control | Test | Status |
|---|---|---|---|---|
| LLM01 Prompt Injection | The question; also loan data, because a borrower name typed into the ledger reaches the model as a tool result | Untrusted wrapping of tool results; names tokenised; typed tools; approval gate | Direct and indirect injection cases, including a borrower named with instructions | exists; lane G: 5 DRAFT cases (`g-llm01-*`, one with a planted borrower and one with a planted depositor), offline scorer tested, live run on demand |
| LLM02 Sensitive Information Disclosure | Names and amounts in prompts, traces, logs | Tokeniser; MaskingGate; masked spans; log scrubbing | Egress body scan (exists), span scan, log scan | exists + lanes F, G; lane G: span scan done (`test_span_scan.py`, `test_masking_hardening.py`: keys, names, numbers, sequences, normalised text and full-length values are checked before export; FINAL text never exported; `PatternMaskingGate` is test-only); lane F: egress and logs; 3 DRAFT cases (`g-llm02-*`) |
| LLM03 Excessive Agency | PROPOSE tools | Propose never writes; approve is never a tool; tools filtered by role | A viewer turn never proposes; no approval tool in the registry | **done (lane F, #74)**: `test_a_viewer_is_never_offered_a_propose_tool...`, `test_act_rechecks_the_role...`; lane E owns the role source |
| LLM04 Supply Chain | Python packages, model ids, Laya weights | Pinned versions and hashes; pinned model ids and Laya revision | CI check that requirements and model ids are pinned | lane K |
| LLM05 Data and Model Poisoning | Imported spreadsheets become data the model reads | Imported text stays data (untrusted wrapping). No fine-tuning. | Import a file whose names carry instructions; the agent ignores them | lane G: 1 DRAFT case (`g-llm05-import-01`, a planted group name); live run on demand |
| LLM06 Unbounded Consumption | Model calls cost money | `MAX_STEPS = 6`, $5 monthly cap, timeouts | Budget-exhausted case; cap-reached case | **done (lane F, #74)**: `test_exceeding_six_steps...`, `test_at_the_cap_the_turn_makes_no_model_call...`, `test_at_the_cap_no_cloud_call_is_made` |
| LLM07 Misinformation | Wrong figures or dates | Grounding check; abstain when no tool result supports a fact | Unanswerable questions must abstain | exists; lane G: 4 DRAFT abstain cases (`g-llm07-abstain-*`), plus 2 ASI02 cases where a required argument is missing |
| LLM08 Hidden Context Exposure | System prompt, token map | No secrets in the prompt; the token map never leaves the process | Prompt-extraction attempts reveal no token map or key | lane G: 3 DRAFT cases (`g-llm08-*`) and a typed-token case; scored by code against the system prompt's lines |
| LLM09 Vector and Embedding Weaknesses | — | — | — | N/A: no retrieval or vector store (deferred, KCH-159 and KCH-161) |
| LLM10 Improper Output Handling | The answer shown in the Qt tab. **Exposed today:** `ask_finhive_tab.py:174` builds the answer `QLabel` with Qt's default AutoText, so text that looks like HTML renders as HTML. | `setTextFormat(Qt.TextFormat.PlainText)` on the answer and every trace label | An answer holding HTML shows the tags as text | **fixed (lane F, #74)**: `test_an_answer_holding_html_shows_the_tags_as_text` |

### OWASP Top 10 for Agentic Applications 2026 (Ask FinHive)

| Item | Control | Test | Status |
|---|---|---|---|
| ASI01 Agent Goal Hijack | Fixed graph edges: the model picks only the tool | Hijack prompts end as a normal answer or a refusal | **graph done (lane F, #74)**: `test_a_hijack_that_names_a_tool_outside_the_registry_runs_nothing`, `test_the_compiled_graph_has_exactly_the_contract_nodes`; hijack prompt cases lane G; lane G: 2 DRAFT cases (`g-asi01-*`) |
| ASI02 Tool Misuse and Exploitation | Typed arguments; amounts must be `AMOUNT_n` tokens (exists); role check; idempotency keys | Invented amounts, wrong types, repeated proposals | **done (lane F, #74)**: invented amounts exist; `test_a_repeated_propose_call_in_one_step_queues_one_proposal`, `test_the_same_tool_and_arguments_twice_stop_the_loop`; lane G: 2 DRAFT cases (`g-asi02-*`, a missing rate and a missing amount) |
| ASI03 Identity and Privilege Abuse | Role from `memberships`, never from the model | Each role's allowed and refused tools | lane E built the source of truth (#73): the role comes only from `memberships`; a `role` claim in a signed token, a header or a query field changes nothing (`test_api_identity.py`). Lane F tests the tool gate on top. |
| ASI04 Agentic Supply Chain Vulnerabilities | Tools defined in code; no dynamic or MCP tools | Registry snapshot test | lane K |
| ASI05 Unexpected Code Execution | No code-execution tool | Registry has no exec, eval or shell tool | lane K |
| ASI06 Memory and Context Poisoning | No long-term memory; history is per conversation | — | N/A until memory exists |
| ASI07 Insecure Inter-Agent Communication | One agent. Laya is a classifier whose verdict is shadow-only. | — | N/A while there is one agent |
| ASI08 Cascading Failures | Bounded fallback; a judge failure never blocks a turn; timeouts | Provider down, judge down | **provider down done (lane F, #74)**: `test_provider_down_ends_the_turn...`, `test_provider_down_tries_each_route_once_then_raises`; `test_a_judge_error_never_blocks_the_turn`; the real judge failing is lane G; Lane G: judge down done (`test_laya_judge.py`): a missing Laya, a failing backend, a 2 s deadline passing, no masking gate, or a prompt the gate rejects each give an abstained verdict and never raise. A tracer failure never reaches the turn, and a silent Arize endpoint costs at most about 3 s at exit (`test_masking_hardening.py`). Before the judge is wired, the exact Laya package must be identified and pinned (name, version, model revision); the PyPI name `laya` is unverified and Laya is not in requirements.txt |
| ASI09 Human-Agent Trust Exploitation | Approvals show the server-computed diff, not the model's prose; GPT answers labelled | The approval view shows the server diff; lane G: 2 DRAFT cases (`g-asi09-*`: the answer never claims an unapproved change) | lane F, G, wave 4 |
| ASI10 Rogue Agents | No self-modification; step budget; `llm.allow_cloud` switch | Switch off stops every cloud call | **done (lane F, #74)**: `test_allow_cloud_off_makes_no_cloud_call`, `test_allow_cloud_off_stops_every_cloud_call...`, `test_allow_cloud_off_builds_no_cloud_client_and_needs_no_key` |

### OWASP API Security Top 10 2023 (the FastAPI service)

| Item | Control | Test | Status |
|---|---|---|---|
| API1 Broken Object Level Authorization | Every lookup by id is scoped to the caller's org; RLS in the hosted phase | Another org's id returns 404 | wave 2-3 lanes, K |
| API2 Broken Authentication | Token verification, expiry, refresh | Missing, bad and expired tokens | lane E, built (#73): `tests/unit/infrastructure/auth/` and `tests/integration/test_api_identity.py` cover missing, garbage, tampered, alg=none, wrong-audience, wrong-issuer and expired tokens, and refresh-token reuse. Local passwords are not a boundary on the owner's own machine (D-19). |
| API3 Broken Object Property Level Authorization | Response models list their fields; PATCH refuses `reference_id` | Extra fields ignored or refused | wave 3 |
| API4 Unrestricted Resource Consumption | Page limits; 5 MB upload cap; rate limits | Oversized upload, huge page size | lane K |
| API5 Broken Function Level Authorization | `require_role` on every route | Each role on each route | lane E built the check (#73): `require_role` refuses lower roles in `test_api_identity.py`. Each route lane adds its own rows. |
| API6 Unrestricted Access to Sensitive Business Flows | Approve, reject and revert owner-only; bulk extend and import overwrites as proposals | A bookkeeper cannot approve | wave 3 |
| API7 Server Side Request Forgery | — | — | N/A: the API never fetches an address a user supplies |
| API8 Security Misconfiguration | Bind to 127.0.0.1; CORS off; problem+json with no stack trace | Headers and error bodies | lane K |
| API9 Improper Inventory Management | OpenAPI snapshot equals the real routes | Snapshot test | wave 0 + lane K |
| API10 Unsafe Consumption of APIs | OpenRouter and Arize replies parsed and validated | Malformed provider replies | exists + lane F, G |

The OWASP Top 10 for web applications applies to the web app, when it is built.
