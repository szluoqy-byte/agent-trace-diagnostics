"""Workspace controls for disposable algorithm cache files."""

import logging

from fastapi import APIRouter, HTTPException
from filelock import Timeout

from tracelens.storage.trajdebug_cache import CacheInUse, TrajDebugCache


logger = logging.getLogger(__name__)


def attach_cache_settings_routes(app, store):
    router = APIRouter(prefix="/api/cache/trajdebug")
    cache = TrajDebugCache(store)

    @router.get("")
    def cache_usage():
        try:
            return cache.usage()
        except OSError as exc:
            logger.warning("Could not read TrajDebug cache usage (%s)", type(exc).__name__)
            raise HTTPException(500, "暂时无法读取 TrajDebug-S 缓存占用，请重试。") from exc

    @router.delete("")
    def clear_cache():
        try:
            return cache.clear()
        except CacheInUse as exc:
            raise HTTPException(409, str(exc)) from exc
        except Timeout as exc:
            raise HTTPException(409, "有另一项缓存清理正在执行，请稍后刷新。") from exc
        except OSError as exc:
            logger.warning("Could not clear TrajDebug cache (%s)", type(exc).__name__)
            raise HTTPException(500, "TrajDebug-S 缓存清理未完成，请重试。") from exc

    app.include_router(router)
