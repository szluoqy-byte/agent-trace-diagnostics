"""Versioned, single-request import for external trace producers."""

import hmac
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, NoReturn

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from tracelens.contracts import Contract
from tracelens.observability import log_event
from tracelens.trajectories.ingest import (
    MAX_BATCH_BYTES, MAX_FILE_BYTES, MAX_IMPORT_FILES, UploadBatch, UploadLimit,
)
from tracelens.trajectories.models import AgentVersion

MAX_REQUEST_BYTES = MAX_BATCH_BYTES + 1024**2  # Allow room for the envelope and multipart headers.
Outcome = Literal["failed", "succeeded", "unknown"]
ErrorCode = Literal["invalid_body", "unauthorized", "write_conflict", "limit_exceeded",
                    "unsupported_media_type", "invalid_request", "invalid_trace"]


class ImportDefaults(Contract):
    agent_version: AgentVersion = Field(default="", description="为没有明确版本的轨迹补充 Agent 版本")
    outcome: Outcome = Field(default="unknown", description="为业务结果未知的轨迹补充验收结论")


class ImportItem(ImportDefaults):
    client_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$",
                                  description="随回执返回的关联 ID，不参与去重")
    data: dict[str, Any] | list[dict[str, Any]] = Field(description="原生轨迹 JSON 对象或同一来源的记录数组")


class JsonBatch(ImportDefaults):
    items: list[ImportItem] = Field(min_length=1, max_length=MAX_IMPORT_FILES)


class ImportedTrace(Contract):
    index: int = Field(ge=0, description="输入序号，从 0 开始。同一输入可解析出多条轨迹")
    client_id: str | None
    source_task_id: str = Field(description="来源任务、会话或追踪 ID")
    trace_id: str = Field(description="轨迹库 ID")
    input_format: str
    status: Literal["created", "reused"]
    agent_version: str
    outcome: Outcome
    conflicts: list[Literal["agent_version", "outcome"]] = Field(description="复用时未被采纳的字段")


class ImportResult(Contract):
    total: int
    added: int
    reused: int
    items: list[ImportedTrace]


class ImportErrorDetail(Contract):
    code: ErrorCode
    message: str
    index: int | None = None
    field: str | None = None


class ImportErrorResponse(Contract):
    detail: ImportErrorDetail


@dataclass(frozen=True)
class Upload:
    content: bytes
    filename: str
    defaults: ImportDefaults
    client_id: str | None = None


def _request_body():
    # Inline the nested schema because OpenAPI resolves local refs from the document root.
    batch = JsonBatch.model_json_schema()
    item = batch.pop("$defs")["ImportItem"]
    # Omitted item fields inherit the batch defaults, even for generated clients.
    for key in ImportDefaults.model_fields:
        item["properties"][key].pop("default", None)
    batch["properties"]["items"]["items"] = item
    form = ImportDefaults.model_json_schema()
    form["properties"]["files"] = {
        "type": "array", "minItems": 1, "maxItems": MAX_IMPORT_FILES,
        "items": {"type": "string", "format": "binary"},
    }
    form["required"] = ["files"]
    return {"required": True, "content": {
        "application/json": {"schema": batch, "example": {
            "agent_version": "v2.1", "outcome": "succeeded",
            "items": [{"client_id": "order-101", "data": {
                "traceId": "trace-101", "id": "reply-101", "type": "GENERATION", "name": "答复",
                "input": [{"role": "user", "content": "订单 101 发货了吗？"}],
                "output": {"role": "assistant", "content": "已发货。"},
            }}],
        }},
        "multipart/form-data": {"schema": form},
    }}


def _reject(status: int, code: ErrorCode, message: str, index: int | None = None, *, field=None) -> NoReturn:
    detail = ImportErrorDetail(code=code, message=message, index=index, field=field)
    log_event("trace.import_rejected", level="WARNING", error_code=code, http_status=status)
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    raise HTTPException(status, detail.model_dump(exclude_none=True), headers=headers)


def _validation_error(exc: ValidationError) -> NoReturn:
    # Neither raw adapter errors nor Pydantic's input values belong in an external response.
    error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
    loc = error["loc"]
    if error["type"] == "json_invalid":
        _reject(400, "invalid_body", "请求体不是有效的 JSON")
    if loc == ("items",) and error["type"] == "too_long":
        _reject(413, "limit_exceeded", f"每批最多 {MAX_IMPORT_FILES} 个输入项")
    index = loc[1] if len(loc) > 1 and loc[0] == "items" and isinstance(loc[1], int) else None
    field = next((key for key in reversed(loc) if key in ImportItem.model_fields or key == "items"), None)
    _reject(422, "invalid_request", "请检查请求字段、类型和取值范围", index, field=field)


async def _limited_stream(request: Request):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_REQUEST_BYTES:
            _reject(413, "limit_exceeded", "请求体超过容量上限")
        yield chunk


def _json_uploads(body: bytearray) -> Iterable[Upload]:
    try:
        batch = JsonBatch.model_validate_json(body)
    except ValidationError as exc:
        _validation_error(exc)
    for index, item in enumerate(batch.items):
        try:
            content = json.dumps(item.data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        except (ValueError, RecursionError):
            _reject(422, "invalid_trace", "轨迹内容不是有效的 JSON", index)
        defaults = ImportDefaults(
            agent_version=item.agent_version if "agent_version" in item.model_fields_set else batch.agent_version,
            outcome=item.outcome if "outcome" in item.model_fields_set else batch.outcome,
        )
        yield Upload(content, "trajectory.json", defaults, item.client_id)


class _CompleteFormParser(MultiPartParser):
    # A truncated stream can otherwise return only the completed files of a batch.
    complete = False

    def on_end(self):
        self.complete = True


async def _file_uploads(request: Request) -> list[Upload]:
    parser = _CompleteFormParser(request.headers, _limited_stream(request), max_files=MAX_IMPORT_FILES, max_fields=2)
    try:
        form = await parser.parse()
    except MultiPartException as exc:
        if exc.message.startswith("Too many files"):
            _reject(413, "limit_exceeded", f"每批最多 {MAX_IMPORT_FILES} 个文件")
        _reject(400, "invalid_body", "请检查 multipart 的边界和表单字段数量")
    try:
        if not parser.complete:
            _reject(400, "invalid_body", "multipart 请求体不完整")
        files = form.getlist("files")
        if not files or not all(isinstance(file, UploadFile) for file in files):
            _reject(422, "invalid_request", "请使用 files 字段上传轨迹文件", field="files")
        fields = [(key, value) for key, value in form.multi_items() if key != "files"]
        if len(dict(fields)) != len(fields):
            _reject(422, "invalid_request", "表单默认值不可重复填写")
        try:
            defaults = ImportDefaults.model_validate(dict(fields))
        except ValidationError as exc:
            _validation_error(exc)
        return [Upload(await file.read(MAX_FILE_BYTES + 1), file.filename or "trajectory.json", defaults)
                for file in files]
    finally:
        await form.close()


def _import_batch(store, expanded_limit: int, uploads: Iterable[Upload]) -> ImportResult:
    batch = UploadBatch(expanded_limit)
    traces, sources = [], []
    for index, upload in enumerate(uploads):
        try:
            parsed = batch.parse(upload.content, upload.filename, agent_version=upload.defaults.agent_version,
                                 outcome=upload.defaults.outcome)
        except UploadLimit as exc:
            _reject(413, "limit_exceeded", str(exc), index)
        except (ValueError, RecursionError):
            _reject(422, "invalid_trace", "请检查轨迹格式和必填内容", index)
        if not parsed:
            _reject(422, "invalid_trace", "输入项中没有轨迹", index)
        traces.extend(parsed)
        sources.extend([(index, upload.client_id)] * len(parsed))

    try:
        result = store.import_traces(traces, details=True)
    except ValueError:
        _reject(409, "write_conflict", "轨迹当前状态不允许写入，请核对业务结果和运行中的任务")

    # The store returns ordered IDs (including repeats) but one final row per distinct ID.
    stored = {row["id"]: row for row in result["items"]}
    created = {tid for tid, row in stored.items() if row["added"]}
    items = []
    for (index, client_id), trace, tid in zip(sources, traces, result["trace_ids"], strict=True):
        row = stored[tid]
        conflicts = []
        if trace.agent_version and trace.agent_version != row["agent_version"]:
            conflicts.append("agent_version")
        if trace.outcome != "unknown" and trace.outcome != row["outcome"]:
            conflicts.append("outcome")
        items.append(ImportedTrace(
            index=index, client_id=client_id, source_task_id=trace.task_id, trace_id=tid,
            input_format=row["input_format"], status="created" if tid in created else "reused",
            agent_version=row["agent_version"], outcome=row["outcome"], conflicts=conflicts,
        ))
        created.discard(tid)
    log_event("trace.imported", file_count=batch.file_count, trace_count=batch.count, request_bytes=batch.total)
    return ImportResult(total=batch.count, added=result["added"], reused=batch.count - result["added"], items=items)


def attach_northbound_routes(app, store, settings):
    # Keep the service token out of model execution settings and diagnostic artifacts.
    token = os.getenv("TRACELENS_NORTHBOUND_TOKEN", "").strip().encode()
    bearer = HTTPBearer(scheme_name="NorthboundBearer", auto_error=False)

    def authenticate(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if not credentials or not hmac.compare_digest(credentials.credentials.encode(), token):
            _reject(401, "unauthorized", "请提供有效的北向接口 Bearer 令牌")

    errors = {
        400: "请求体损坏", 401: "令牌缺失或无效", 409: "写入冲突",
        413: "超过导入上限", 415: "不支持的媒体类型", 422: "参数或轨迹无效",
    }

    @app.post("/api/northbound/v1/traces/batch-import", tags=["北向接口"], summary="批量导入轨迹到轨迹库",
              operation_id="batchImportTraces", dependencies=[Depends(authenticate)] if token else [],
              openapi_extra={"requestBody": _request_body()},
              responses={code: {"description": message, "model": ImportErrorResponse}
                         for code, message in errors.items()})
    async def batch_import(request: Request) -> ImportResult:
        """整批校验，按采集内容去重，最多 50 条。单项未填写的版本和业务结果继承整批默认值。

        返回每条轨迹的入库结果。不会创建任务或触发诊断。
        """
        media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media == "application/json":
            body = bytearray()
            async for chunk in _limited_stream(request):
                body.extend(chunk)
            uploads = _json_uploads(body)
        elif media == "multipart/form-data":
            uploads = await _file_uploads(request)
        else:
            _reject(415, "unsupported_media_type", "请使用 application/json 或 multipart/form-data")
        return await run_in_threadpool(_import_batch, store, settings.archive_import_max_bytes, uploads)
