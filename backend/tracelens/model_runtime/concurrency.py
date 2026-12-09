"""Workspace slots shared by sync and async model clients across worker processes."""

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
import os
from pathlib import Path
import sqlite3
import time

from filelock import FileLock, Timeout

from tracelens.model_runtime.connections import DATABASE_NAME
from tracelens.model_runtime.rate_limit import rate_limit_delay, request_cooldown
from tracelens.model_runtime.request_log import model_attempt
from tracelens.observability import log_event, log_scope


MAX_MODEL_CONCURRENCY = 16
POLL_INTERVAL = 0.05
WORKSPACE_ENV = "TRACELENS_MODEL_SLOT_WORKSPACE"
LIMIT_ENV = "TRACELENS_MODEL_SLOT_LIMIT"


def postpone_if_throttled(cooldown, response, *, operation, stage=None):
    if cooldown is None or (delay := rate_limit_delay(response)) is None:
        return False
    cooldown.postpone(delay)
    with log_scope(operation=operation, stage=stage):
        log_event("model.rate_limited", level="WARNING", http_status=response.status_code, retry_after_seconds=delay)
    return True


def model_slot_environment(settings):
    return {WORKSPACE_ENV: str(settings.data_dir.resolve()), LIMIT_ENV: str(settings.llm_concurrency)}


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
        database = self.workspace / "tracelens.sqlite3"
        if database.is_file():
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                row = db.execute("""
                    SELECT json_extract(value, '$.llm_concurrency')
                    FROM workspace_meta WHERE key='runtime_settings_v1'
                """).fetchone()
            if row and type(row[0]) is int:
                return max(1, min(MAX_MODEL_CONCURRENCY, row[0]))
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
    def request(self):
        while (slot := self.try_acquire()) is None:
            time.sleep(POLL_INTERVAL)
        try:
            yield
        finally:
            slot.release()

    @asynccontextmanager
    async def async_request(self):
        while (slot := self.try_acquire()) is None:
            await asyncio.sleep(POLL_INTERVAL)
        try:
            yield
        finally:
            slot.release()

    def attach(self, client, *, operation="inference", model=None, stage=None):
        send = client.send

        def limited_send(request, *args, **kwargs):
            cooldown = request_cooldown(self.directory, request, enabled=True, stream=kwargs.get("stream"))
            started = time.monotonic()
            rate_retry = 0
            while True:
                if cooldown and (remaining := cooldown.remaining()) > 0:
                    time.sleep(min(remaining, 60))
                    continue
                with self.request():
                    if cooldown and cooldown.remaining() > 0:
                        continue
                    wait = round((time.monotonic() - started) * 1000, 2)
                    with model_attempt(request, operation=operation, model=model, stage=stage, queue_wait_ms=wait,
                                       rate_limit_retry=rate_retry) as complete:
                        response = send(request, *args, **kwargs)
                        complete(response)
                    if not postpone_if_throttled(cooldown, response, operation=operation, stage=stage):
                        return response
                    response.close()
                rate_retry += 1
                started = time.monotonic()

        client.send = limited_send

    def attach_async(self, client, *, operation="inference", model=None, wait_on_rate_limit=True):
        send = client.send

        async def limited_send(request, *args, **kwargs):
            cooldown = request_cooldown(self.directory, request, enabled=wait_on_rate_limit, stream=kwargs.get("stream"))
            started = time.monotonic()
            rate_retry = 0
            while True:
                if cooldown and (remaining := cooldown.remaining()) > 0:
                    await asyncio.sleep(min(remaining, 60))
                    continue
                async with self.async_request():
                    if cooldown and cooldown.remaining() > 0:
                        continue
                    wait = round((time.monotonic() - started) * 1000, 2)
                    with model_attempt(request, operation=operation, model=model, queue_wait_ms=wait,
                                       rate_limit_retry=rate_retry) as complete:
                        response = await send(request, *args, **kwargs)
                        complete(response)
                    if not postpone_if_throttled(cooldown, response, operation=operation):
                        return response
                    await response.aclose()
                rate_retry += 1
                started = time.monotonic()

        client.send = limited_send
