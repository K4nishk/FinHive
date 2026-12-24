# FinHive API conventions (FastAPI)

| Field | Value |
|---|---|
| Status | **Decided** (ARB D-19). Binding on every API lane. |
| Date | 2026-12-01 |
| Framework | FastAPI, Pydantic v2 models, OpenAPI generated from the code |
| Code | `src/FinHive/finhive_app/api/`, a presentation layer next to PySide6 |
| Contract | `src/FinHive/finhive_app/api/app.py` |

## Shape

1. **One router per service.** `finhive_app/api/routers/<service>.py` exports `router`. The services and their prefixes are fixed in `finhive_app/api/app.py` (`ROUTERS`). A wave 3 lane owns exactly one router file, its models file and its tests.
2. **Routes are thin.** A route parses the request, checks the role, calls one use case and maps the DTO to a response model. No business rule lives in a route. If a rule is missing from the use case, add it there, with a use-case test.
3. **Routes are `def`, not `async def`.** SQLAlchemy is synchronous here, so FastAPI runs each route in its thread pool. The agent stream is the only exception (`StreamingResponse`, server-sent events).
4. **Models.** Request models end in `Request`, responses in `Response`, list items in `Summary`. Reuse an existing `application/dtos` model when its fields match exactly (seam API-S3). Money is `int` rupees. Dates are `date` (ISO 8601, R8).
5. **Container.** Routes get use cases from the desktop's `Container` through `Depends(get_container)`. There is no second wiring.

## Sign-in and roles

6. Every route except `GET /api/admin/health` takes `Depends(get_principal)` or `Depends(require_role(Role.X))`.
7. Roles: viewer < bookkeeper < owner. The minimum role for each endpoint is in `API_ENDPOINT_PLAN.md`. Approve, reject and revert are owner-only.
8. The role comes from the `memberships` table, never from a token claim.
9. Test every role restriction at the API, not by checking that a button is hidden.

## Status codes and errors

10. Success codes: `200` read or update, `201` created (with `Location`), `202` sent to the approval queue (with `batch_id`), `204` deleted or cancelled.
11. Every error is `application/problem+json` with a stable `code`. Clients branch on `code`, never on text.
12. Codes in use: `invalid_credentials`, `invalid_token`, `token_expired`, `no_membership`, `forbidden`, `signin_unavailable`, `password_change_required`, `password_refused`, `email_exists`, `team_key_missing`, `not_found`, `validation_failed`, `version_conflict`, `if_match_required`, `preview_stale`, `already_committed`, `import_file_invalid`, `import_too_large`, `import_type_unsupported`, `import_rolled_back`, `approval_conflicts`, `internal_error`, `invalid_cursor`, `method_not_allowed`, `bad_request`, `conflict`, `payload_too_large`, `unsupported_media_type`, `rate_limited`, `http_error`. `http_error` is any other status that an `HTTPException` carries; the exception's own `detail` is never shown.
13. An error body never holds a name, a group or an amount. A `500` carries the exception type name only, never `str(exc)`. One exception: import row messages quote the cell value back to the person who uploaded the file, over the same connection. They are never logged.

## Edits, versions and paging

14. **Stale edits.** Every editable resource has a `version`. `GET` returns it as `ETag`. `PATCH`, `DELETE` and the import commit need `If-Match`. A missing header is `428 if_match_required`. A wrong version is `409 version_conflict` with the current resource.
15. **Paging.** Lists return `Page[T]` with `next_cursor`. Cursors are opaque. Sorting on encrypted columns happens in the app (ARB design decision 05). A cursor is signed and bound to the caller's organisation and user, the route template and the list's filter and sort values, so a replay by another user, organisation, endpoint or filter is `400 invalid_cursor`. It holds a key (a reference id), never a name or an amount, and never grants access. Lists sorted in the app by an encrypted column page by reference id or offset, never by the sort value. Routers use `CursorsDep` (see `finhive_app/api/paging.py`).
16. **Idempotency.** A repeated import commit returns `409 already_committed` with the first result.

## Data protection

17. Nothing reaches a model unmasked (the `MaskingGate`). Nothing reaches a log or a trace unmasked.
18. Logs carry ids, codes, counts and timings only.
19. **Local phase.** The service binds to `127.0.0.1` only, on port 8765. CORS stays off until the web app needs it.
20. **Hosted phase.** The master key is a Vercel sensitive environment variable and is never in Supabase.
20a. **Hosted-phase debt: the cursor key.** The local phase makes a fresh random cursor key for each process (one worker, loopback, nothing on disk); a restart sends clients back to page one, and `--workers N` or `--reload` would break paging across workers. The hosted phase (many instances, cold starts) needs: a stable key derived with HKDF from a dedicated sensitive environment variable under its own purpose label (for example `finhive/api/cursor/v1`, never the master data key itself); a key id in the cursor's version prefix so the key can rotate (accept the previous key for one rotation period); and an issued-at time with a maximum age, so a cursor expires.

## Tests (the definition of done)

21. **OpenAPI snapshot.** `tests/api/test_openapi_snapshot.py` compares `/api/openapi.json` with the committed `tests/api/openapi.json`. A change to the contract updates the snapshot in the same PR, and the PR says so.
22. **Parity.** For each endpoint, the same input through the use case and through `TestClient` gives the same DTO.
23. **Roles.** One test per role per endpoint, for the allowed and the refused case.
24. **Clean logs.** A raw scan of captured logs finds no demo-ledger name, group or amount.
25. **Query count.** List endpoints run a fixed number of queries, whatever the page size (the N+1 rule).
26. **See it fail first.** As in the `verify-change` skill.
