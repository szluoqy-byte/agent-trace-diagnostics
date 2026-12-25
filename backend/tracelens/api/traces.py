"""Trace library, imports, execution views and captured source routes."""

from base64 import b64decode
import json
from datetime import timezone
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import quote

from fastapi import File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import AwareDatetime, Field, ValidationError, model_validator

from tracelens.contracts import Contract
from tracelens.evaluation.samples import load_official_samples
from tracelens.observability import log_event
from tracelens.storage.deletion import DeleteSelection
from tracelens.trajectories.sources import source_bundle, trace_with_source_summary
from tracelens.trajectories.conversation_view import conversation_view
from tracelens.trajectories.execution_view import workbench_execution
from tracelens.trajectories.gdeclaw_view import archived_event_packet, performance_steps, step_performance
from tracelens.trajectories.gdeclaw_reader import read_gdeclaw
from tracelens.trajectories.gdeclaw_preview import call_preview
from tracelens.trajectories.ingest import expanded_bytes, parse_upload
from tracelens.trajectories.originals import stored_original
from tracelens.trajectories.registry import registered_adapters
from tracelens.trajectories.adapters import ImportExpansionLimit
from tracelens.trajectories.adapters.gdeclaw_blobs import open_archive
from tracelens.trajectories.models import OutcomeDeviation, trajectory_format

from .records import json_packet, require_trace, write_or_conflict


class TraceOutcome(Contract):
    outcome: Literal['failed','succeeded']
    outcome_deviation: OutcomeDeviation | None = None

    @model_validator(mode="after")
    def check_deviation(self):
        if self.outcome_deviation and self.outcome != 'failed':
            raise ValueError('仅业务失败的轨迹支持填写业务结果偏差分析')
        return self


class TraceOutcomeBatch(TraceOutcome):
    ids: list[str] = Field(min_length=1)


class TraceOutcomeEdit(TraceOutcome):
    expected_revision: int | None = Field(default=None, ge=0)


def attach_trace_routes(app, store, settings):
    @app.get("/api/traces")
    def traces():
        return [{"id": t["id"], "title": t["title"], "created_at": t["created_at"],
                 **{key: t["data"][key] for key in ("dataset", "task_id", "outcome", "kind", "source")},
                 "input_format": trajectory_format(t["data"]),
                 "steps": len(t["data"]["messages"])} for t in store.traces()]

    @app.get("/api/traces/{trace_id}")
    def trace(trace_id: str):
        return trace_with_source_summary(require_trace(store, trace_id))

    @app.delete("/api/traces/{trace_id}")
    def delete_trace(trace_id: str):
        try:
            write_or_conflict(lambda: store.delete_trace(trace_id))
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"deleted": True}

    @app.post('/api/traces/batch-delete')
    def delete_traces(body: DeleteSelection):
        result = store.delete_traces(body.ids)
        log_event("trace.batch_deleted", completed_count=len(result["deleted_ids"]), failed_count=len(result["skipped"]))
        return result

    @app.get("/api/traces/{trace_id}/execution")
    def trace_execution(trace_id: str, summary: bool = False):
        data = require_trace(store, trace_id)["data"]
        view = workbench_execution(data, summary=summary)
        if summary:
            return view
        if data.get("gdeclaw"):
            view["performance_steps"] = performance_steps(data)
        if (data.get("gdeclaw") or {}).get("archive"):
            for call in view["calls"]:
                call.pop("raw", None)
                call.pop("resolved_completion", None)
                call.pop("records", None)
        return view

    @app.get("/api/traces/{trace_id}/conversation")
    def trace_conversation(trace_id: str, offset: int = Query(0, ge=0)):
        data = require_trace(store, trace_id, with_archive=True)["data"]
        try:
            return conversation_view(data, offset)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get('/api/trace-library')
    def trace_library(
        page: int = Query(1, ge=1), page_size: Literal['10', '20', '50'] = '10',
        search: str = Query('', max_length=200),
        diagnosis: Literal['all', 'pending', 'active', 'queued', 'running', 'completed', 'failed', 'outdated'] = 'all',
        business: Literal['all', 'failed', 'succeeded', 'unknown'] = 'all',
        input_format: str = 'all',
        review: Literal['all', 'human', 'confirmed', 'modified', 'rejected'] = 'all',
        created_from: AwareDatetime | None = None,
        created_before: AwareDatetime | None = None,
        selection: bool = False,
    ):
        if input_format not in {"all", "messages"} and input_format not in registered_adapters():
            raise HTTPException(422, '未注册的轨迹格式')
        if created_from is not None and created_before is not None and created_from >= created_before:
            raise HTTPException(422, '入库时间范围无效。')
        return store.trace_library(page, int(page_size), search.strip(), diagnosis, business, input_format, review=review,
                                   created_from=created_from.astimezone(timezone.utc).isoformat() if created_from is not None else None,
                                   created_before=created_before.astimezone(timezone.utc).isoformat() if created_before is not None else None,
                                   selection=selection)

    @app.get('/api/trace-library/{trace_id}/history')
    def trace_library_history(trace_id: str, latest_only: bool = False):
        history = store.trace_library_history(trace_id, latest_only=latest_only)
        if history is None:
            raise HTTPException(404, '轨迹不存在')
        return history

    @app.patch('/api/trace-library/{trace_id}/outcome')
    def fill_trace_outcome(trace_id: str, body: TraceOutcomeEdit):
        try:
            write_or_conflict(lambda: store.fill_trace_outcome(
                trace_id, body.outcome, body.outcome_deviation, body.expected_revision))
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {'outcome':body.outcome}

    @app.patch('/api/trace-library/outcomes')
    def fill_trace_outcomes(body: TraceOutcomeBatch):
        result = store.fill_trace_outcomes(body.ids, body.outcome, body.outcome_deviation)
        log_event("trace.batch_outcome_set", outcome=body.outcome, trace_count=len(body.ids))
        return result

    @app.get("/api/traces/{trace_id}/original")
    def original_trace(trace_id: str):
        original = store.original_file(trace_id)
        if original is None:
            data = require_trace(store, trace_id)["data"]
            if source := data.get("gdeclaw"):
                # Historical ZIPs are embedded in the row. Older loose events remain JSONL.
                return gdeclaw_download(trace_id, source, bool(source.get("archive")))
            original = stored_original(data)
        media = {"json": "application/json", "jsonl": "application/x-ndjson",
                 "zip": "application/zip", "bin": "application/octet-stream"}
        filename = f"trace-{quote(trace_id, safe='')}.{original.extension}"
        return Response(original.content, media_type=media[original.extension],
                        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                 "Cache-Control": "no-store"})

    @app.get("/api/traces/{trace_id}/otel")
    def otel_source(trace_id: str):
        data = require_trace(store, trace_id)["data"]
        provenance = data.get("otel")
        if not provenance:
            raise HTTPException(404, "该轨迹没有 OTel 来源")
        bundle = {**provenance, "message_sources": [{"step": m["step"], "source_refs": m.get("source_refs", [])} for m in data["messages"]]}
        return Response(json.dumps(bundle, ensure_ascii=False, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="otel-source-{trace_id}.json"'})

    @app.get("/api/traces/{trace_id}/deepagent")
    def deepagent_source(trace_id: str, download: bool = False):
        data = require_trace(store, trace_id)["data"]
        if not data.get("deepagent"):
            raise HTTPException(404, "该轨迹尚未保存 DeepAgent 原始 span")
        headers = {"Content-Disposition": f'attachment; filename="deepagent-source-{trace_id}.json"'} if download else None
        return Response(json.dumps(source_bundle(data), ensure_ascii=False, indent=2), media_type="application/json", headers=headers)

    @app.get("/api/traces/{trace_id}/gdeclaw")
    def gdeclaw_source(trace_id: str, archive: bool = False):
        data = require_trace(store, trace_id, with_archive=True)["data"]
        if not (source := data.get("gdeclaw")):
            raise HTTPException(404, "该轨迹没有 GDEClaw 原始记录")
        return gdeclaw_download(trace_id, source, archive)

    def gdeclaw_download(trace_id, source, archive):
        filename = f"gdeclaw-source-{quote(trace_id, safe='')}.{'zip' if archive else 'jsonl'}"
        headers = {"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"}
        if archive:
            packaged = source.get("archive")
            if not packaged or not packaged.get("content_base64"):
                raise HTTPException(404, "该轨迹没有原始 GDEClaw ZIP")
            return Response(b64decode(packaged["content_base64"]), media_type="application/zip", headers=headers)
        def events():
            with read_gdeclaw(source) as reader:
                for number in range(1, len(reader.records) + 1):
                    yield json.dumps(reader.raw(number), ensure_ascii=False) + "\n"
        return StreamingResponse(events(), media_type="application/x-ndjson; charset=utf-8", headers=headers)

    @app.get("/api/traces/{trace_id}/gdeclaw/blob")
    def gdeclaw_blob(trace_id: str, member: str = Query(min_length=1, max_length=4096)):
        data = require_trace(store, trace_id, with_archive=True)["data"]
        packaged = (data.get("gdeclaw") or {}).get("archive")
        if not packaged or not packaged.get("content_base64"):
            raise HTTPException(404, "该轨迹没有原始 GDEClaw ZIP")
        with open_archive(b64decode(packaged["content_base64"])) as bundle:
            try:
                info = bundle.getinfo(member)
            except KeyError:
                raise HTTPException(404, "该文件不在 GDEClaw ZIP 中") from None
            if info.is_dir():
                raise HTTPException(404, "该文件不在 GDEClaw ZIP 中")
            content = bundle.read(info)
        filename = quote(PurePosixPath(info.filename).name, safe="")
        return Response(content, media_type="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})

    @app.get("/api/traces/{trace_id}/gdeclaw/calls/{span_id}/preview")
    def gdeclaw_call_preview(trace_id: str, span_id: str):
        data = require_trace(store, trace_id, with_archive=True)["data"]
        try:
            result = call_preview(data, span_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if result is None:
            raise HTTPException(404, "未找到对应的 GDEClaw 归档记录")
        return result

    @app.get("/api/traces/{trace_id}/gdeclaw/events/{step}/performance")
    def gdeclaw_event_performance(trace_id: str, step: int):
        data = require_trace(store, trace_id, with_archive=True)["data"]
        try:
            metrics = step_performance(data, step)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if metrics is None:
            raise HTTPException(404, "该步骤没有 GDEClaw 事件")
        return metrics

    @app.get("/api/traces/{trace_id}/gdeclaw/events/{step}")
    def gdeclaw_event(trace_id: str, step: int, offset: int | None = Query(None, ge=0), download: bool = False):
        data = require_trace(store, trace_id, with_archive=True)["data"]
        try:
            packet = archived_event_packet(data, step)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if packet is None:
            raise HTTPException(404, "该轨迹步骤没有已保存的 GDEClaw 归档报文")
        if offset is not None or download:
            return json_packet(packet["event"], f"gdeclaw-event-{step}.json", offset=offset or 0, download=download)
        return packet

    @app.post("/api/import")
    async def import_files(files: list[UploadFile] = File(...), outcome: str = Form("")):
        if outcome not in {"", "failed", "succeeded"}:
            raise HTTPException(422, "运行结果必须为 failed 或 succeeded")
        if len(files) > 50:
            raise HTTPException(413, "每批最多导入 50 个文件")
        parsed, total, expanded = [], 0, 0
        expanded_limit = settings.gdeclaw_import_max_bytes
        try:
            for file in files:
                content = await file.read(10 * 1024 * 1024 + 1)
                total += len(content)
                if total > 20 * 1024 * 1024 or len(content) > 10 * 1024 * 1024:
                    raise HTTPException(413, "单文件最多 10MB，每批最多 20MB")
                trajectories = parse_upload(content, file.filename or "trajectory.json", workbench=True,
                                            expanded_archive_limit=expanded_limit - expanded)
                expanded += expanded_bytes(trajectories)
                parsed.extend(trajectories)
                if len(parsed) > 50:
                    raise HTTPException(413, "每批最多导入 50 条轨迹")
        except ImportExpansionLimit as e:
            log_event("trace.import_rejected", level="WARNING", file_count=len(files), error_type=type(e).__name__)
            raise HTTPException(413, str(type(e)(expanded_limit))) from e
        except (ValueError, UnicodeDecodeError, ValidationError) as e:
            log_event("trace.import_rejected", level="WARNING", file_count=len(files), error_type=type(e).__name__)
            raise HTTPException(422, str(e)) from e
        if not parsed:
            raise HTTPException(422, "文件中没有轨迹")
        for trajectory in parsed:
            if trajectory.outcome == "unknown" and outcome:
                trajectory.outcome = outcome
        # Validate the entire batch before writing anything.
        result = write_or_conflict(lambda: store.import_traces(parsed))
        trace_ids = result["trace_ids"]
        log_event("trace.imported", file_count=len(files), trace_count=len(trace_ids), request_bytes=total,
                  trace_id=trace_ids[0] if len(trace_ids) == 1 else None)
        return result

    @app.post("/api/samples")
    def samples():
        if not settings.enable_validation_data:
            raise HTTPException(404, "当前工作区未启用评测数据导入")
        try:
            parsed = load_official_samples(settings.data_dir / "sources")
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(409, "官方测试集尚未下载或校验失败，请运行 .venv/bin/python scripts/fetch_samples.py") from exc
        return {"trace_ids": [store.add_trace(t)["id"] for t in parsed]}
