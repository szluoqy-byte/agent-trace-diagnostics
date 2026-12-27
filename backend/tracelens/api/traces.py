"""Trace library, imports and shared reading routes for all registered formats."""

from datetime import timezone
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import AwareDatetime, Field, ValidationError, model_validator

from tracelens.contracts import Contract
from tracelens.evaluation.samples import load_official_samples
from tracelens.observability import log_event
from tracelens.storage.deletion import DeleteSelection
from tracelens.trajectories.conversation_view import conversation_view
from tracelens.trajectories.execution_view import workbench_execution
from tracelens.trajectories.ingest import expanded_bytes, parse_upload
from tracelens.trajectories.models import AgentVersion, OutcomeDeviation, trajectory_format
from tracelens.trajectories.originals import stored_original
from tracelens.trajectories.registry import ImportExpansionLimit, registered_adapters
from tracelens.trajectories.sources import trace_with_source_summary

from .records import require_trace, write_or_conflict
from .trace_sources import attach_trace_source_routes


class VersionEdit(Contract):
    expected: dict[str, AgentVersion] = Field(min_length=1)
    agent_version: AgentVersion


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
    outcome: Literal['failed','succeeded','unknown']
    business_analysis: OutcomeDeviation | None = None
    expected_business_analysis: OutcomeDeviation | None = None
    expected_revision: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_business_analysis(self):
        if self.outcome == 'failed' and self.business_analysis:
            raise ValueError('业务失败时请将分析填写在业务结果偏差分析中')
        if self.outcome == 'unknown' and self.business_analysis is None:
            raise ValueError('保留未知结果时请提供业务结果分析')
        return self


def attach_trace_routes(app, store, settings):
    attach_trace_source_routes(app, store)

    @app.get("/api/traces")
    def traces():
        return [{"id": t["id"], "title": t["title"], "created_at": t["created_at"],
                 **{key: t["data"][key] for key in ("dataset", "task_id", "outcome", "kind", "source")},
                 "input_format": trajectory_format(t["data"]), "agent_version": t["data"].get("agent_version", ""),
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
        return workbench_execution(data, summary=summary)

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
        agent: str | None = Query(None, pattern=r'^(unknown|[0-9a-f]{64})$'),
        agent_version: AgentVersion | None = None,
    ):
        if input_format not in {"all", "messages"} and input_format not in registered_adapters():
            raise HTTPException(422, '未注册的轨迹格式')
        if created_from is not None and created_before is not None and created_from >= created_before:
            raise HTTPException(422, '入库时间范围无效。')
        return store.trace_library(page, int(page_size), search.strip(), diagnosis, business, input_format, review=review,
                                   created_from=created_from.astimezone(timezone.utc).isoformat() if created_from is not None else None,
                                   created_before=created_before.astimezone(timezone.utc).isoformat() if created_before is not None else None,
                                   selection=selection, agent=agent, agent_version=agent_version)

    @app.patch('/api/trace-library/agent-version')
    def change_agent_version(body: VersionEdit):
        return write_or_conflict(lambda: store.set_agent_version(body.expected, body.agent_version))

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
                trace_id, body.outcome, body.outcome_deviation, body.expected_revision,
                business_analysis=body.business_analysis, expected_business_analysis=body.expected_business_analysis))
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
            try:
                original = stored_original(data)
            except FileNotFoundError as exc:
                raise HTTPException(404, str(exc)) from None
        media = {"json": "application/json", "jsonl": "application/x-ndjson", "csv": "text/csv",
                 "zip": "application/zip", "bin": "application/octet-stream"}
        filename = f"trace-{quote(trace_id, safe='')}.{original.extension}"
        return Response(original.content, media_type=media[original.extension],
                        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                 "Cache-Control": "no-store"})

    @app.post("/api/import")
    async def import_files(files: list[UploadFile] = File(...), outcome: str = Form(""),
                           agent_version: Annotated[AgentVersion, Form()] = ""):
        if outcome not in {"", "failed", "succeeded"}:
            raise HTTPException(422, "运行结果必须为 failed 或 succeeded")
        if len(files) > 50:
            raise HTTPException(413, "每次最多导入 50 个文件")
        parsed, total, expanded = [], 0, 0
        expanded_limit = settings.archive_import_max_bytes
        try:
            for file in files:
                content = await file.read(10 * 1024 * 1024 + 1)
                total += len(content)
                if total > 20 * 1024 * 1024 or len(content) > 10 * 1024 * 1024:
                    raise HTTPException(413, "单文件最多 10MB，每次最多 20MB")
                trajectories = parse_upload(content, file.filename or "trajectory.json", workbench=True,
                                            expanded_archive_limit=expanded_limit - expanded)
                expanded += expanded_bytes(trajectories)
                parsed.extend(trajectories)
                if len(parsed) > 50:
                    raise HTTPException(413, "每次最多导入 50 条轨迹")
        except ImportExpansionLimit as e:
            log_event("trace.import_rejected", level="WARNING", file_count=len(files), error_type=type(e).__name__)
            raise HTTPException(413, str(type(e)(expanded_limit))) from e
        except (ValueError, UnicodeDecodeError, ValidationError) as e:
            log_event("trace.import_rejected", level="WARNING", file_count=len(files), error_type=type(e).__name__)
            raise HTTPException(422, str(e)) from e
        if not parsed:
            raise HTTPException(422, "文件中没有轨迹")
        for trajectory in parsed:
            trajectory.agent_version = trajectory.agent_version or agent_version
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
