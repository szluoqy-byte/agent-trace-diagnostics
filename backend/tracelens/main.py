"""FastAPI application composition and static workbench serving."""

from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api.cache_settings import attach_cache_settings_routes
from .api.diagnoses import attach_diagnosis_routes, job_detail
from .api.model_settings import MODEL_SETTINGS_PATH, attach_model_settings_routes
from .api.northbound import attach_northbound_routes
from .api.patterns import attach_pattern_routes
from .api.playground import attach_playground_routes, validation_detail
from .api.runtime_settings import attach_runtime_settings_routes
from .api.request_log import RequestLog
from .api.tasks import attach_task_routes
from .api.traces import attach_trace_routes
from .config import ROOT, Settings
from .diagnosis.engines.trajdebug.report import ENGINE_VERSION, UPSTREAM_COMMIT, UPSTREAM_URL
from .model_runtime.execution import ENVIRONMENT_FIELDS, active_execution, load_runtime_settings, runtime_snapshot, snapshot
from .model_runtime.http import verify_model_ssl
from .observability import ServiceLog, log_event, log_exception, log_scope
from .storage.sqlite import Store
from .trajectories.registry import public_formats
from .workflows.queue import JobQueue


def create_app(settings=None, *, frontend_dir=None):
    settings = settings or Settings()
    service_log = ServiceLog.from_environment(settings.data_dir)
    with log_scope(service=service_log):
        try:
            formats = public_formats()
            store = Store(settings.data_dir)
            store.purge_deleted_artifacts()
            loaded_settings = load_runtime_settings(store, settings)
            for key in ENVIRONMENT_FIELDS:
                setattr(settings, key, getattr(loaded_settings, key))
            store.model_connections.migrate_runtime(runtime_snapshot(settings))
            execution, connection_id = active_execution(store, settings)
            store.freeze_legacy_runs(snapshot(execution, connection_id))
        except Exception as exc:
            log_exception("service.initialization_failed", exc)
            raise
    queue = JobQueue(store, settings)

    @asynccontextmanager
    async def lifespan(app):
        with log_scope(service=service_log):
            try:
                await queue.start()
                log_event("service.started", workers=queue.worker_limit)
                yield
            except Exception as exc:
                log_exception("service.lifecycle_failed", exc)
                raise
            finally:
                await queue.stop()
                log_event("service.stopped")

    app = FastAPI(title="天罗智能轨迹诊断 API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(RequestLog, service=service_log)
    app.state.store = store
    app.state.settings = settings

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        log_event("api.validation_failed", level="WARNING", error_type=type(exc).__name__,
                  failed_count=len(exc.errors()), route=getattr(request.scope.get("route"), "path", "/unmatched"))
        if request.url.path.startswith(MODEL_SETTINGS_PATH):
            return JSONResponse({'detail': '请检查模型配置和运行参数的格式及取值范围'}, status_code=422)
        if request.url.path in {"/api/playground/run", "/api/playground/preview"}:
            return JSONResponse({"detail": validation_detail(exc.errors())}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.get("/api/config")
    def config():
        execution, _ = active_execution(store, settings)
        return {"ready": execution.ready, "model": execution.model, "base_url": execution.base_url,
                "has_key": bool(execution.api_key), "stream": execution.stream, "model_verify_ssl": verify_model_ssl(),
                **runtime_snapshot(execution),
                "trajectory_formats": formats,
                "engine": ENGINE_VERSION, "algorithm": "TrajDebug",
                "upstream_commit": UPSTREAM_COMMIT, "upstream_url": UPSTREAM_URL}

    attach_trace_routes(app, store, settings)
    attach_northbound_routes(app, store, settings)
    attach_diagnosis_routes(app, store, settings)
    attach_task_routes(app, store, settings, partial(job_detail, store))
    attach_pattern_routes(app, store)
    attach_playground_routes(app, store, settings)
    attach_model_settings_routes(app, store.model_connections, settings, queue)
    attach_runtime_settings_routes(app, store, settings, queue)
    attach_cache_settings_routes(app, store)

    dist = Path(frontend_dir) if frontend_dir is not None else ROOT / "frontend" / "dist"
    if (dist / 'index.html').is_file() and (dist / 'assets').is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
        template_dir = dist / 'templates'
        if not template_dir.is_dir():
            template_dir = ROOT / 'frontend' / 'public' / 'templates'
        if template_dir.is_dir():
            app.mount("/templates", StaticFiles(directory=template_dir), name="templates")
        @app.get("/")
        def index():
            return FileResponse(dist / "index.html")
    return app


app = create_app()
