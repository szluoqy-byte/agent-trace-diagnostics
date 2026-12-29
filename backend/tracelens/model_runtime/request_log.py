"""Record metadata for each actual HTTP attempt, including retries."""

from contextlib import contextmanager
import json
from time import monotonic
from uuid import uuid4

import httpx

from tracelens.model_runtime.request_parameters import sdk_parameters
from tracelens.observability import CURRENT, log_event, log_scope, safe_provider_id


USAGE_FIELDS = {"prompt_tokens": "input_tokens", "completion_tokens": "output_tokens", "total_tokens": "total_tokens"}
PROVIDER_ID_HEADERS = ("x-request-id", "request-id", "x-amzn-requestid", "x-ms-request-id", "x-tt-logid", "cf-ray")
FINISH_REASONS = {"stop", "length", "content_filter", "tool_calls", "function_call"}
CONTENT_TYPES = {"application/json": "json", "text/html": "html", "text/plain": "text", "text/event-stream": "stream"}


@contextmanager
def model_call():
    if CURRENT.get() is None:
        yield
        return
    with log_scope(model_call_id=uuid4().hex):
        yield


async def complete_chat(client, *, stream=False, **parameters):
    # Group every HTTP attempt of a single completion under one call ID.
    with model_call():
        return await client.chat.completions.create(**sdk_parameters(parameters, stream=stream))


def integer(value):
    if type(value) is int:
        return value if value >= 0 else None
    if isinstance(value, str) and len(value) <= 16 and value.isascii() and value.isdecimal():
        return int(value)
    return None


def response_metrics(response):
    # Most model callers receive a buffered response. Never consume streams
    # just to collect logging metadata.
    try:
        content = response.content
    except httpx.ResponseNotRead:
        return {"response_bytes": integer(response.headers.get("content-length"))}
    result = {"response_bytes": response.extensions.get("sse_bytes", len(content))}
    if not response.is_success:
        return result
    try:
        body = json.loads(content)
    except (ValueError, RecursionError):
        return result
    if not isinstance(body, dict):
        return result
    usage = body.get("usage")
    if isinstance(usage, dict):
        result.update({target: integer(usage.get(source)) for source, target in USAGE_FIELDS.items()})
        if isinstance(details := usage.get("prompt_tokens_details"), dict):
            result["cached_input_tokens"] = integer(details.get("cached_tokens"))
        if isinstance(details := usage.get("completion_tokens_details"), dict):
            result["reasoning_tokens"] = integer(details.get("reasoning_tokens"))
    choices = body.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        reason = choices[0].get("finish_reason")
        if isinstance(reason, str) and reason in FINISH_REASONS:
            result["finish_reason"] = reason
    return result


@contextmanager
def model_attempt(request, *, operation, model=None, stage=None, queue_wait_ms=None, rate_limit_retry=0, retry_index=None):
    if CURRENT.get() is None:
        yield lambda response: None
        return
    try:
        size = len(request.content)
    except httpx.RequestNotRead:
        size = integer(request.headers.get("content-length"))
    excluded = tuple(value for _, value in request.headers.multi_items())
    if isinstance(model, str) and any(model in value for value in excluded):
        model = None
    if retry_index is None:
        retry_index = integer(request.headers.get("x-stainless-retry-count"))
    metadata = {"request_bytes": size, "retry_index": retry_index}
    if rate_limit_retry:
        metadata["rate_limit_retry"] = rate_limit_retry
    if queue_wait_ms is not None:
        metadata["queue_wait_ms"] = queue_wait_ms
    started = monotonic()
    with log_scope(model_request_id=uuid4().hex, operation=operation, model=model, stage=stage):
        log_event("model.request.started", **metadata)
        def complete(response):
            provider_id = next((value for name in PROVIDER_ID_HEADERS
                                if (value := safe_provider_id(response.headers.get(name), excluded))), None)
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if "sse_bytes" in response.extensions:
                content_type = "text/event-stream"
            log_event("model.request.finished", level="WARNING" if response.status_code >= 400 else "INFO",
                      http_status=response.status_code, provider_request_id=provider_id,
                      response_type=CONTENT_TYPES.get(content_type, "other") if content_type else None,
                      duration_ms=round((monotonic() - started) * 1000, 2), **metadata,
                      **response_metrics(response))
        try:
            yield complete
        except BaseException as exc:
            log_event("model.request.failed", level="WARNING", error_type=type(exc).__name__,
                      duration_ms=round((monotonic() - started) * 1000, 2), **metadata)
            raise
