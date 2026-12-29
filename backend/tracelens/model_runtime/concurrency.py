"""Workspace slots shared by sync and async model clients across worker processes."""

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
import os
from pathlib import Path
import sqlite3
import time

import httpx
from filelock import FileLock, Timeout

from tracelens.model_runtime import activity
from tracelens.model_runtime.connections import DATABASE_NAME, environment_runtime
from tracelens.model_runtime.retry import Attempts, bound_sync_body, check_completion
from tracelens.model_runtime.request_log import model_attempt


MAX_MODEL_CONCURRENCY = 16
POLL_INTERVAL = 0.05
WORKSPACE_ENV = "TRACELENS_MODEL_SLOT_WORKSPACE"
LIMIT_ENV = "TRACELENS_MODEL_SLOT_LIMIT"


def model_slot_environment(settings):
    return {**activity.worker_environment(), WORKSPACE_ENV: str(settings.data_dir.resolve()), LIMIT_ENV: str(settings.llm_concurrency)}


class ModelSlots:
    def __init__(self, workspace, default_limit):
        self.workspace = Path(workspace).resolve()
        self.default_limit = default_limit
        self.directory = self.workspace / ".model-slots"
        self.directory.mkdir(parents=True, exist_ok=True)

    @classmethod
    def for_settings(cls, settings):
        return cls(settings.data_dir, settings.llm_concurrency)

    @classmethod
    def from_environment(cls):
        workspace = os.getenv(WORKSPACE_ENV)
        return cls(workspace, int(os.environ[LIMIT_ENV])) if workspace else None

    def limit(self):
        connections = self.workspace / DATABASE_NAME
        if connections.is_file():
            try:
                with closing(sqlite3.connect(connections.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                    row = db.execute("""
                        SELECT json_extract(runtime, '$.llm_concurrency')
                        FROM model_connections WHERE purpose='diagnosis' AND is_default=1
                    """).fetchone()
                if row and type(row[0]) is int:
                    return max(1, min(MAX_MODEL_CONCURRENCY, row[0]))
            except sqlite3.OperationalError as exc:
                # Offline runners can open a workspace before the app upgrades its connection schema.
                if not str(exc).startswith(("no such column:", "no such table:")):
                    raise
        limit = environment_runtime(self.workspace).get("llm_concurrency")
        if type(limit) is int:
            return max(1, min(MAX_MODEL_CONCURRENCY, limit))
        return max(1, min(MAX_MODEL_CONCURRENCY, self.default_limit))

    def try_acquire(self):
        try:
            with FileLock(self.directory / "admission.lock", timeout=0):
                limit = self.limit()
                return self._reserve_slot(limit)
        except Timeout:
            return None
        except sqlite3.OperationalError as exc:
            # Extended SQLite codes such as SQLITE_BUSY_RECOVERY retain the primary code.
            error_code = getattr(exc, "sqlite_errorcode", 0)
            if error_code & 0xff == sqlite3.SQLITE_BUSY:
                return None
            raise

    def _reserve_slot(self, limit):
        candidate = None
        occupied = 0
        try:
            # Count every occupied slot, including slots above a newly lowered limit.
            for number in range(MAX_MODEL_CONCURRENCY):
                slot = FileLock(self.directory / f"{number}.lock", timeout=0)
                try:
                    slot.acquire()
                except Timeout:
                    occupied += 1
                    if occupied >= limit:
                        return None
                else:
                    if candidate is None:
                        candidate = slot
                    else:
                        slot.release()
            admitted, candidate = candidate, None
            return admitted
        finally:
            if candidate:
                candidate.release()

    @contextmanager
    def request(self, attempts=None):
        while (slot := self.try_acquire()) is None:
            time.sleep(min(POLL_INTERVAL, attempts.remaining()) if attempts else POLL_INTERVAL)
        try:
            yield
        finally:
            slot.release()

    @asynccontextmanager
    async def async_request(self, attempts=None):
        while (slot := self.try_acquire()) is None:
            await asyncio.sleep(min(POLL_INTERVAL, attempts.remaining()) if attempts else POLL_INTERVAL)
        try:
            yield
        finally:
            slot.release()

    def attach(self, client, *, operation="inference", model=None, stage=None, max_retries=None):
        send = client.send
        client.event_hooks["response"].append(bound_sync_body)

        def limited_send(request, *args, **kwargs):
            plan = Attempts(self.directory, request, operation=operation, stage=stage,
                            stream=kwargs.get("stream"), wait_on_rate_limit=True, max_retries=max_retries)
            while True:
                if delay := plan.wait():
                    time.sleep(delay)
                with self.request(plan):
                    if plan.cooldown and plan.cooldown.remaining() > 0:
                        continue
                    activity.worker_progress()
                    with attempt(plan, model) as complete:
                        if timeout := read_timeout(plan.request):
                            plan.request.extensions["model_deadline"] = time.monotonic() + timeout
                        response = send(plan.request, *args, **kwargs)
                        complete(response)
                        if not plan.retry_response(response):
                            return response
                        response.close()
                plan.started = time.monotonic()

        client.send = limited_send

    def attach_async(self, client, *, operation="inference", model=None, wait_on_rate_limit=True, max_retries=None):
        send = client.send

        async def limited_send(request, *args, **kwargs):
            plan = Attempts(self.directory, request, operation=operation, stage=None,
                            stream=kwargs.get("stream"), wait_on_rate_limit=wait_on_rate_limit, max_retries=max_retries)
            while True:
                if delay := plan.wait():
                    await asyncio.sleep(delay)
                async with self.async_request(plan):
                    if plan.cooldown and plan.cooldown.remaining() > 0:
                        continue
                    activity.progress()
                    with attempt(plan, model) as complete:
                        try:
                            async with asyncio.timeout(read_timeout(plan.request)):
                                response = await send(plan.request, *args, **kwargs)
                        except TimeoutError as exc:
                            raise httpx.ReadTimeout("Model response deadline exceeded") from exc
                        complete(response)
                        if not plan.retry_response(response):
                            return response
                        await response.aclose()
                plan.started = time.monotonic()

        client.send = limited_send


def read_timeout(request):
    return (request.extensions.get("timeout") or {}).get("read")


@contextmanager
def attempt(plan, model):
    """Sleep and acquire outside this scope. Only network errors are replayable."""
    try:
        with model_attempt(plan.request, operation=plan.operation, model=model, stage=plan.stage,
                           queue_wait_ms=plan.admitted(), rate_limit_retry=plan.rate_retries,
                           retry_index=plan.retries if plan.is_completion else None) as record:
            def complete(response):
                if plan.is_completion and response.is_success:
                    check_completion(response)
                record(response)
            yield complete
    except httpx.HTTPError as exc:
        if not plan.backoff(exc=exc):
            raise
