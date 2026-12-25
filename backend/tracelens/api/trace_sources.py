"""Compatibility endpoints for native span mappings and archived event attachments.

Keep these URLs usable by historical reports independently of format discovery.
New formats use /original and the shared execution and Playground endpoints.
"""

import json
from base64 import b64decode
from pathlib import PurePosixPath
from urllib.parse import quote

from fastapi import HTTPException, Query
from fastapi.responses import Response, StreamingResponse

from tracelens.trajectories.gdeclaw.blobs import open_archive
from tracelens.trajectories.gdeclaw.preview import call_preview
from tracelens.trajectories.gdeclaw.reader import read_gdeclaw
from tracelens.trajectories.gdeclaw.view import archived_event_packet, step_performance
from tracelens.trajectories.sources import source_bundle

from .records import json_packet, require_trace


def attach_trace_source_routes(app, store):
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
