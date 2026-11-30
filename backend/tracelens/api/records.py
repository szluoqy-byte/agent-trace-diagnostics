"""Consistent HTTP errors for reading and updating persisted records."""

from fastapi import HTTPException


def require_trace(store, trace_id):
    trace = store.trace(trace_id)
    if not trace:
        raise HTTPException(404, "轨迹不存在")
    return trace


def require_job(store, job_id):
    job = store.job(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    return job


def write_or_conflict(call):
    try:
        return call()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
