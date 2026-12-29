"""A sliding idle deadline, independent of the number of calls in a job."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
from uuid import uuid4

from tracelens.observability import integer_env, log_event


PULSE_ENV = "TRACELENS_WORKER_PULSE"
_ACTIVITY = ContextVar("job_activity", default=None)


@dataclass
class Activity:
    last_progress: float
    path: Path


def progress():
    if active := _ACTIVITY.get():
        active.last_progress = asyncio.get_running_loop().time()


def worker_environment():
    if active := _ACTIVITY.get():
        return {PULSE_ENV: str(active.path)}
    return {}


def worker_progress():
    # The main service never reads from a child's stdout while it is computing
    # AgentDebugX results. A timestamp also covers long parallel TrajDebug stages.
    if path := os.getenv(PULSE_ENV):
        try:
            Path(path).touch()
        except OSError:
            log_event("worker.pulse_failed", level="WARNING")


def idle_seconds():
    return integer_env("TRACELENS_JOB_IDLE_SECONDS", 3600, 60, 86400)


@asynccontextmanager
async def watch_job(directory):
    loop = asyncio.get_running_loop()
    idle = idle_seconds()
    path = directory / f".job-{uuid4().hex}.pulse"
    active = Activity(loop.time(), path)
    token = _ACTIVITY.set(active)
    last = None
    async with asyncio.timeout(None) as timer:
        async def monitor():
            nonlocal last
            while True:
                try:
                    stamp = path.stat().st_mtime_ns
                except OSError:
                    stamp = None
                if stamp is not None and last != stamp:
                    last = stamp
                    progress()
                remaining = active.last_progress + idle - loop.time()
                if remaining <= 0:
                    timer.reschedule(loop.time())
                    return
                await asyncio.sleep(min(30, remaining))

        watcher = asyncio.create_task(monitor())
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            _ACTIVITY.reset(token)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                log_event("worker.pulse_cleanup_failed", level="WARNING")
