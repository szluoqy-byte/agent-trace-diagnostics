"""Consistent HTTP errors for reading and updating persisted records."""

import json

from fastapi import HTTPException
from fastapi.responses import StreamingResponse


def require_trace(store, trace_id, *, with_archive=False):
    trace = store.trace(trace_id, with_archive=True) if with_archive else store.trace(trace_id)
    if not trace:
        raise HTTPException(404, "轨迹不存在")
    return trace


def require_job(store, job_id):
    job = store.job(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    return job


def json_packet(data, filename, *, offset=0, download=False):
    encoded = json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(data)
    if download:
        return StreamingResponse(encoded, media_type="application/json",
                                 headers={"Content-Disposition": f'attachment; filename="{filename}"'})
    limit = offset + 64000
    position = 0
    parts = []
    for fragment in encoded:
        end = position + len(fragment)
        if end > offset and position < limit:
            parts.append(fragment[max(0, offset - position):limit - position])
        if end > limit:
            return {"body": "".join(parts), "is_json": True, "next_offset": limit}
        position = end
    return {"body": "".join(parts), "is_json": True, "next_offset": None}


def write_or_conflict(call):
    try:
        return call()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
