"""One retry budget per buffered model call, shared by async and isolated clients."""

import json
import random
import time

import httpx

from tracelens.observability import log_event
from .errors import context_rejected, reservation_rejected
from .rate_limit import rate_limit_delay, request_cooldown, retry_after
from .streaming import StreamError

MAX_RATE_RETRIES = 5
MAX_WAIT_SECONDS = 900
MAX_OUTPUT_REDUCTIONS = 3


def retryable_error(exc):
    if isinstance(exc, StreamError):
        return exc.code in {"incomplete_stream", "invalid_stream", "provider_error"}
    return isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError,
                            httpx.DecodingError, httpx.ProxyError))


def check_completion(response):
    """Reject broken HTTP 200 envelopes before SDK decoding or caching.

    Empty answers, refusals and output truncation inside a valid completion
    belong to the individual stages, which have their own repair rules.
    """
    try:
        data = response.json()
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or not isinstance(choices := data.get("choices"), list) or data.get("error"):
        raise httpx.RemoteProtocolError("Invalid chat completion envelope")
    if choices:
        choice = choices[0]
        if (not isinstance(choice, dict) or not isinstance(choice.get("finish_reason"), (str, type(None)))
                or not isinstance(message := choice.get("message"), dict)
                or not isinstance(message.get("content"), (str, type(None)))):
            raise httpx.RemoteProtocolError("Invalid chat completion message")
    # Some gateways send a valid JSON object as text/plain. Only normalize it
    # after validation, so the SDK cannot hand a raw string to the workflow.
    response.headers["content-type"] = "application/json"


def smaller_reservation(request, response, operation):
    if response.status_code not in (400, 422):
        return None
    try:
        body = response.json()
        payload = json.loads(request.content)
    except (ValueError, RecursionError, httpx.RequestNotRead):
        return None
    if not isinstance(payload, dict) or not reservation_rejected(response.status_code, body):
        return None
    # Prefer a smaller evidence window when the workflow can reconstruct it.
    if operation in {"inspection", "improvement_generation", "trace_assessment"} and context_rejected(
            response.status_code, body):
        return None
    key = "max_completion_tokens" if "max_completion_tokens" in payload else "max_tokens"
    current = payload.get(key)
    if type(current) is not int or current <= 1024:
        return None
    # Preserve the entire prompt, original step offsets and evidence IDs.
    payload[key] = max(1024, min(4096, current // 2))
    headers = request.headers.copy()
    headers.pop("content-length", None)
    return httpx.Request(request.method, request.url, headers=headers, json=payload,
                         extensions=request.extensions.copy()), payload[key]


class Attempts:
    def __init__(self, directory, request, *, operation, stage, stream, wait_on_rate_limit, max_retries):
        self.operation, self.stage = operation, stage
        self.cooldown = request_cooldown(directory, request, enabled=wait_on_rate_limit, stream=stream)
        # Plain HTTP users (Playground, connection tests) retain one-shot semantics.
        self.is_completion = max_retries is not None and self.cooldown is not None
        self.max_retries = max_retries or 0
        self.request = request
        self.retries = self.rate_retries = self.reductions = 0
        self.delay = 0
        self.wait_budget = MAX_WAIT_SECONDS
        self.started = time.monotonic()

    def remaining(self):
        left = self.wait_budget - (time.monotonic() - self.started)
        if left <= 0:
            raise httpx.PoolTimeout("Model admission wait exhausted")
        return left

    def wait(self):
        delay = max(self.delay, self.cooldown.remaining() if self.cooldown else 0)
        self.delay = 0
        if delay > self.remaining():
            raise httpx.PoolTimeout("Model cooldown exceeds remaining wait budget")
        return delay

    def admitted(self):
        self.wait_budget = self.remaining()
        return round((time.monotonic() - self.started) * 1000, 2)

    def backoff(self, exc=None, response=None):
        if self.retries >= self.max_retries or not self.is_completion:
            return False
        if exc is not None and not retryable_error(exc):
            return False
        delay = retry_after(response.headers, time.time()) if response is not None else None
        if delay is None:
            delay = random.uniform(0.5, 1.0) * 2 ** self.retries
        if delay >= self.wait_budget:
            return False
        self.delay = max(0.05, delay)
        self.retries += 1
        log_event("model.retry", level="WARNING", operation=self.operation, stage=self.stage,
                  http_status=response.status_code if response is not None else None,
                  error_type=type(exc).__name__ if exc is not None else None,
                  retry_index=self.retries, retry_after_seconds=self.delay)
        return True

    def retry_response(self, response):
        if self.cooldown is None or response.headers.get("x-should-retry") == "false":
            return False
        if (delay := rate_limit_delay(response)) is not None:
            self.cooldown.postpone(min(delay, MAX_WAIT_SECONDS))
            exhausted = self.rate_retries >= MAX_RATE_RETRIES or delay >= self.wait_budget
            log_event("model.rate_limited", level="WARNING", operation=self.operation, stage=self.stage,
                      http_status=response.status_code, retry_after_seconds=delay,
                      rate_limit_retry=self.rate_retries, error_code="wait_exhausted" if exhausted else None)
            self.rate_retries += 1
            return not exhausted
        if not self.is_completion:
            return False
        if response.status_code in (408, 409, 425) or 500 <= response.status_code < 600:
            return self.backoff(response=response)
        # Discovery has its own token learning and segmentation policy.
        if self.operation != "issue_discovery" and self.reductions < MAX_OUTPUT_REDUCTIONS:
            if lower := smaller_reservation(self.request, response, self.operation):
                self.request, limit = lower
                self.reductions += 1
                log_event("model.output_budget_reduced", operation=self.operation, stage=self.stage,
                          output_limit=limit, http_status=response.status_code)
                return True
        return False


class TimedBody(httpx.SyncByteStream):
    """Also bound a sync response that keeps sending data before each read timeout."""

    def __init__(self, stream, deadline):
        self.stream, self.deadline = stream, deadline

    def __iter__(self):
        for block in self.stream:
            if time.monotonic() >= self.deadline:
                raise httpx.ReadTimeout("Model response deadline exceeded")
            yield block

    def close(self):
        self.stream.close()


def bound_sync_body(response):
    if deadline := response.request.extensions.get("model_deadline"):
        response.stream = TimedBody(response.stream, deadline)
