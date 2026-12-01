"""Workspace controls for disposable algorithm cache files."""

from typing import Literal

from fastapi import APIRouter, HTTPException
from filelock import Timeout

from tracelens.storage.cache_maintenance import CacheInUse, CacheMaintenance
from tracelens.storage.engine_cache import CACHE_LABELS
from tracelens.observability import log_event, log_exception


CacheEngine = Literal["trajdebug", "agentdebugx", "chief", "trace"]


def attach_cache_settings_routes(app, store):
    router = APIRouter(prefix="/api/cache")
    caches = {engine: CacheMaintenance(store, engine) for engine in CACHE_LABELS}

    def usage(engine):
        try:
            return caches[engine].usage()
        except OSError as exc:
            log_exception("cache.read_failed", exc, engine=engine)
            raise HTTPException(500, f"暂时无法读取 {CACHE_LABELS[engine]} 缓存占用，请重试。") from exc

    @router.get("")
    def all_cache_usage():
        return {engine: usage(engine) for engine in caches}

    @router.get("/{engine}")
    def cache_usage(engine: CacheEngine):
        return usage(engine)

    @router.delete("/{engine}")
    def clear_cache(engine: CacheEngine):
        try:
            result = caches[engine].clear()
            log_event("cache.cleared", engine=engine)
            return result
        except CacheInUse as exc:
            log_event("cache.clear_blocked", level="WARNING", engine=engine, error_code="in_use")
            raise HTTPException(409, str(exc)) from exc
        except Timeout as exc:
            log_event("cache.clear_blocked", level="WARNING", engine=engine, error_code="busy")
            raise HTTPException(409, "该算法的缓存清理正在执行，请稍后刷新。") from exc
        except OSError as exc:
            log_exception("cache.clear_failed", exc, engine=engine)
            raise HTTPException(500, f"{CACHE_LABELS[engine]} 缓存清理未完成，请重试。") from exc

    app.include_router(router)
