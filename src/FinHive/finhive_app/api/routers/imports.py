"""Import a security spreadsheet (wave 3, lane W-I; R6.3 to R6.5, API-08 to API-10).

Three steps, so a person sees what a file would do before anything is written:

1. `POST /api/imports` (multipart, one `file` part, `.csv` or `.xlsx`, up to 5 MiB): the file is
   read and checked, and the answer is a PREVIEW. Nothing is written. The file waits in memory
   (never on disk) for 30 minutes.
2. `POST /api/imports/{id}/commit`: new rows are added at once. A row that names a security that
   exists does not replace it: those rows wait together in ONE approval (a `Replace` report), 202.
3. `DELETE /api/imports/{id}` throws a preview away (204).

Bookkeeper and owner may import; a viewer gets 403 on all three (ARD section 8). A route parses
the request, calls `ImportSecurities` and maps its DTO; the rules live there.

`?target=securities|deposits` (default securities) says which list a file fills (Q209). The
preview is kept with its target and the commit uses the kept one; a commit that names the other
list is a 409 and writes nothing. The file is client data:
no response, log line or error body carries a cell's text, a name or an amount, only our codes.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request, Response
from fastapi.concurrency import run_in_threadpool
from python_multipart.multipart import MultipartParser, parse_options_header

from finhive_app.api.deps import BookkeeperDep, ContainerDep
from finhive_app.api.errors import ledger_busy_problem, problem_response
from finhive_app.api.import_store import (
    PREVIEW_TTL_SECONDS,
    GuardedReader,
    ImportStore,
    StoreFull,
)
from finhive_app.api.models.common import APPROVAL_PATH, FieldProblem, Problem
from finhive_app.api.models.imports import (
    MAX_ITEMS,
    ImportCommitAccepted,
    ImportCommitApplied,
    ImportCreated,
    ImportPreview,
    ImportTarget,
    to_items,
    to_warnings,
)
from finhive_app.application.deposit_list import deposit_uow
from finhive_app.application.dtos.import_dto import ImportPreviewDTO, ImportResultDTO
from finhive_app.application.interfaces.identity import Principal
from finhive_app.application.interfaces.spreadsheet import ImportMessageCode, SpreadsheetSource
from finhive_app.application.use_cases.data.import_securities import (
    API_IMPORT_RULES,
    DEPOSIT_IMPORT_RULES,
    ImportSecurities,
)
from finhive_app.domain.services.reference_id_service import DepositReferenceIdService
from finhive_app.infrastructure.csv.import_service import FIELDS

router = APIRouter(prefix="/api/imports", tags=["imports"])

_ERRORS = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Your role cannot import (a viewer cannot)"},
}
_NOT_FOUND = {
    404: {"model": Problem, "description": "No such preview: it is not yours, or it has expired"}
}
ImportIdPath = Annotated[str, Path(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")]


# ---- the multipart body ---------------------------------------------------------------------


class _BadUpload(Exception):
    """The body is not one acceptable file part. `code` is ours; nothing of the body is kept."""

    def __init__(self, code: str, status: int = 422) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _file_part(content_type: str | None, body: bytes) -> SpreadsheetSource:
    """The one `file` part of a multipart body, held in memory (never a temporary file: the
    framework's own upload object spools a part over 1 MiB to disk, so it is not used).
    The client's file name is read for its suffix only, and never kept."""
    kind, options = parse_options_header(content_type or "")
    boundary = options.get(b"boundary")
    if kind != b"multipart/form-data" or not boundary:
        raise _BadUpload("multipart_required", 415)

    parts: list[dict] = []
    state = {"field": b"", "value": b""}

    def on_part_begin() -> None:
        parts.append({"headers": {}, "data": bytearray()})

    def on_header_field(data: bytes, start: int, end: int) -> None:
        state["field"] += data[start:end]

    def on_header_value(data: bytes, start: int, end: int) -> None:
        state["value"] += data[start:end]

    def on_header_end() -> None:
        parts[-1]["headers"][state["field"].lower()] = state["value"]
        state["field"] = state["value"] = b""

    def on_part_data(data: bytes, start: int, end: int) -> None:
        parts[-1]["data"] += data[start:end]

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_part_data": on_part_data,
        },
    )
    try:
        parser.write(body)
        parser.finalize()
    except Exception as exc:  # noqa: BLE001 - python-multipart's own errors; none is shown
        raise _BadUpload("multipart_invalid") from exc

    files = []
    for part in parts:
        _, disposition = parse_options_header(part["headers"].get(b"content-disposition", b""))
        if disposition.get(b"name") != b"file":
            raise _BadUpload("unknown_part")
        files.append((disposition.get(b"filename", b""), bytes(part["data"])))
    if len(files) != 1:
        raise _BadUpload("file_required")
    filename, data = files[0]
    lowered = filename.decode("utf-8", errors="replace").lower()
    suffix = ".xlsx" if lowered.endswith(".xlsx") else ".csv" if lowered.endswith(".csv") else None
    if suffix is None:
        raise _BadUpload("file_type_not_allowed")
    if not data:
        raise _BadUpload("file_empty")
    return SpreadsheetSource(f"import{suffix}", data)


# ---- helpers --------------------------------------------------------------------------------

def _upload_refusal(exc: _BadUpload) -> Response:
    if exc.status == 415:
        return problem_response(415, "unsupported_media_type", "Unsupported media type")
    return problem_response(
        422,
        "validation_failed",
        "The upload is not valid",
        errors=[FieldProblem(loc=["body", "file"], code=exc.code)],
    )



def _importer(container, target: str) -> ImportSecurities:
    reader = GuardedReader(container.get_spreadsheet_reader())
    if target == "deposits":
        return ImportSecurities(
            deposit_uow(container.get_uow),
            reader,
            container.clock,
            rules=DEPOSIT_IMPORT_RULES,
            ids=DepositReferenceIdService,
            event_bus=container.event_bus,
        )
    return ImportSecurities(
        container.get_uow,
        reader,
        container.clock,
        rules=API_IMPORT_RULES,
        event_bus=container.event_bus,
    )


def _preview_model(dto: ImportPreviewDTO) -> ImportPreview:
    return ImportPreview(
        total_new=dto.total_new,
        total_replace=dto.total_overwrite,
        replace_sample=dto.sample_overwrite_ids,
        total_invalid=dto.total_invalid,
        problems=to_items(dto.problem_items),
        problems_truncated=len(dto.problem_items) > MAX_ITEMS,
        notes=to_items(dto.note_items),
        warnings=to_warnings(dto.warning_items),
        total_warnings=len(dto.warning_items),
        # Our own field names: a header is the file's text, so it is never sent back.
        columns_read=[name for name in FIELDS if name in set(dto.column_map.values())],
        ignored_columns=len(dto.ignored_columns),
    )


def _preview(
    container, principal: Principal, store: ImportStore, source: SpreadsheetSource, target: str
):
    """The blocking part of an upload: read, check, keep. Returns a response."""
    preview = _importer(container, target).preview(source)
    if preview.file_error:
        code = ImportMessageCode.FILE_UNREADABLE
        if preview.error_items:
            code = preview.error_items[0].code
        return problem_response(
            422,
            "validation_failed",
            "The file cannot be imported",
            errors=[FieldProblem(loc=["body", "file"], code=code.value)],
        )
    try:
        import_id = store.add(principal, source, preview.overwrite_ids, target)
    except StoreFull:
        return problem_response(
            429,
            "too_many_previews",
            "Too many previews are waiting: commit or delete one",
            headers={"Retry-After": "60"},
        )
    created = ImportCreated(
        import_id=import_id,
        expires_in=PREVIEW_TTL_SECONDS,
        target=target,
        preview=_preview_model(preview),
    )
    return Response(
        content=created.model_dump_json(),
        status_code=201,
        media_type="application/json",
        headers={"Location": f"/api/imports/{import_id}"},
    )


@router.post(
    "",
    status_code=201,
    response_model=ImportCreated,
    responses={
        **_ERRORS,
        201: {
            "description": "The preview; `Location` is the import's URL. Nothing has been written",
            "headers": {
                "Location": {"schema": {"type": "string"}, "description": "/api/imports/{id}"}
            },
        },
        413: {"model": Problem, "description": "The request is over 5 MiB"},
        415: {"model": Problem, "description": "The body is not multipart/form-data"},
        422: {"model": Problem, "description": "No usable `file` part, or the file cannot be read"},
        429: {"model": Problem, "description": "Too many previews are waiting"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {
                                "type": "string",
                                "format": "binary",
                                "description": "A .csv or .xlsx file, up to 5 MiB",
                            }
                        },
                    }
                }
            },
        }
    },
)
async def upload_import(
    request: Request,
    principal: BookkeeperDep,
    container: ContainerDep,
    target: ImportTarget = "securities",
):
    """Check a CSV or XLSX file and say what importing it would do (R6.3). Nothing is written.
    A row that names a security that exists will wait for the owner; a row naming a deleted security's
    id, or an archived security, is refused. Every message is a code, a line and a field."""
    body = await request.body()
    try:
        # The parse is CPU work on up to 5 MiB (102,801 tiny parts held the loop for 0.5 s, N7),
        # so it runs in the thread pool with the rest of the upload.
        source = await run_in_threadpool(_file_part, request.headers.get("content-type"), body)
    except _BadUpload as exc:
        return _upload_refusal(exc)
    return await run_in_threadpool(
        _preview, container, principal, request.app.state.import_store, source, target
    )


def _accepted(result: ImportResultDTO) -> Response:
    body = ImportCommitAccepted(
        report_id=result.report_id,
        inserted=result.inserted,
        queued=result.queued,
        skipped=result.skipped,
        skipped_items=to_items(result.error_items),
        skipped_truncated=len(result.error_items) > MAX_ITEMS,
    )
    return Response(
        content=body.model_dump_json(),
        status_code=202,
        media_type="application/json",
        headers={"Location": f"{APPROVAL_PATH}/{result.report_id}"},
    )


@router.post(
    "/{import_id}/commit",
    response_model=ImportCommitApplied,
    responses={
        **_ERRORS,
        **_NOT_FOUND,
        202: {
            "model": ImportCommitAccepted,
            "description": (
                "New rows were added; the rows that replace a security wait for the owner. "
                "`Location` is the approval's URL"
            ),
            "headers": {
                "Location": {"schema": {"type": "string"}, "description": "/api/approvals/{id}"}
            },
        },
        409: {
            "model": Problem,
            "description": (
                "Nothing was written: the ledger changed since the preview (`ledger_changed`),"
                " or `target` is not the preview's (`import_target_mismatch`; the preview is kept)"
            ),
        },
        422: {"model": Problem, "description": "The file can no longer be read"},
        503: {
            "model": Problem,
            "description": (
                "The ledger is busy (`ledger_busy`): nothing was written and the preview is "
                "kept. Try again after `Retry-After` seconds"
            ),
            "headers": {"Retry-After": {"schema": {"type": "string"}}},
        },
        500: {"model": Problem, "description": "A row could not be saved: nothing was written"},
    },
)
def commit_import(
    principal: BookkeeperDep,
    import_id: ImportIdPath,
    container: ContainerDep,
    request: Request,
    target: ImportTarget | None = None,
):
    """Apply what the preview showed (R6.4, R6.6). New rows are added at once; rows that replace
    a security are queued for the owner, together, in one report (202). The whole import is one
    transaction: if the ledger no longer matches the preview, or a row cannot be saved, nothing
    is written (409). A preview commits once."""
    store = request.app.state.import_store
    stored = store.take(principal, import_id)
    if stored is None:
        raise HTTPException(status_code=404)
    if target is not None and target != stored.target:
        store.restore(import_id, stored)
        return problem_response(
            409,
            "import_target_mismatch",
            "This preview was made for the other list; nothing was imported",
        )
    result = _importer(container, stored.target).commit(
        stored.source, approved_overwrites=stored.overwrite_ids
    )
    if any(item.code == ImportMessageCode.LEDGER_BUSY for item in result.error_items):
        # Another writer held the lock past the timeout. Nothing was written, so the preview
        # waits for a second try (S5).
        store.restore(import_id, stored)
        return ledger_busy_problem()

    if result.rolled_back:
        changed = any(i.code == ImportMessageCode.LEDGER_CHANGED for i in result.error_items)
        if changed:
            return problem_response(
                409,
                "ledger_changed",
                "The ledger changed since the preview; nothing was imported. Preview again",
            )
        return problem_response(
            500, "import_failed", "A row could not be saved; nothing was imported"
        )
    if result.report_id:
        return _accepted(result)
    if result.errors and not (result.inserted or result.skipped):
        return problem_response(
            422,
            "validation_failed",
            "The file cannot be imported",
            errors=[
                FieldProblem(loc=["body", "file"], code=ImportMessageCode.FILE_UNREADABLE.value)
            ],
        )
    return ImportCommitApplied(
        inserted=result.inserted,
        queued=0,
        skipped=result.skipped,
        skipped_items=to_items(result.error_items),
        skipped_truncated=len(result.error_items) > MAX_ITEMS,
    )


@router.delete(
    "/{import_id}",
    status_code=204,
    response_class=Response,
    responses={**_ERRORS, **_NOT_FOUND},
)
def delete_import(
    principal: BookkeeperDep, import_id: ImportIdPath, request: Request
) -> Response:
    """Throw a preview away (R6.5). Its file leaves memory at once."""
    if not request.app.state.import_store.discard(principal, import_id):
        raise HTTPException(status_code=404)
    return Response(status_code=204)
