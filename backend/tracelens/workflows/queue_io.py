"""Isolate SQLite contention from the event loop and from model retry budgets."""

import asyncio
import sqlite3

from tracelens.observability import log_event
from tracelens.storage.recovery import busy


async def storage_call(func, *args, **kwargs):
    """Replay atomic DB operations only on lock contention. Drain on shutdown
    so no late thread can claim or publish data after queue ownership changes.
    """
    for retry in range(4):
        work = asyncio.create_task(asyncio.to_thread(func, *args, **kwargs))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            await asyncio.gather(work, return_exceptions=True)
            raise
        except sqlite3.OperationalError as exc:
            if retry == 3 or not busy(exc):
                raise
            log_event("queue.storage_busy", level="WARNING", retry_index=retry + 1)
            await asyncio.sleep(0.1 * 2 ** retry)
