"""Correlate API requests without storing URLs, headers or request bodies."""

from time import monotonic
from uuid import uuid4

from starlette.responses import JSONResponse

from tracelens.observability import log_event, log_exception, log_scope


METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


class RequestLog:
    def __init__(self, app, service):
        self.app, self.service = app, service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        started = monotonic()
        status = None

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", []),
                                                  (b"x-request-id", request_id.encode("ascii"))]}
            await send(message)

        def metadata():
            ids = {key: scope.get("path_params", {}).get(key)
                   for key in ("task_id", "run_id", "trace_id", "job_id", "connection_id")}
            route = getattr(scope.get("route"), "path", "/unmatched")
            method = scope["method"]
            return {"method": method if method in METHODS else "OTHER", "route": route, **ids}

        with log_scope(service=self.service, request_id=request_id):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception as exc:
                log_exception("api.exception", exc, http_status=500, **metadata())
                if status is not None:
                    # Preserve an aborted response while avoiding an upstream
                    # exception message in the Uvicorn error stream.
                    raise RuntimeError(f"API response interrupted ({request_id})") from None
                response = JSONResponse({"detail": "服务处理失败，请联系管理员。", "request_id": request_id}, status_code=500)
                await response(scope, receive, send_with_id)
            finally:
                if status is not None:
                    level = ("ERROR" if status >= 500 else "WARNING" if status >= 400
                             else "DEBUG" if scope["method"] in {"GET", "HEAD", "OPTIONS"} else "INFO")
                    log_event("api.request", level=level, http_status=status,
                              duration_ms=round((monotonic() - started) * 1000, 2), **metadata())
