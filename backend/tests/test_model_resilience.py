"""Inject failures at the HTTP boundary. No external endpoints or credentials."""

import asyncio
import json

import httpx
import pytest
from openai import APIStatusError, APITimeoutError

from tracelens.config import Settings
from tracelens.model_runtime import retry
from tracelens.model_runtime.chat import chat_completions
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.streaming import attach_streaming
from tracelens.model_runtime.rate_limit import rate_limit_delay


URL = "https://fixture.invalid/v1"
MESSAGES = [{"role": "user", "content": "retain all evidence #12"}]
ANSWER = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "grounded"},
                       "finish_reason": "stop"}]}


async def call(monkeypatch, tmp_path, reply, *, retries=2, timeout=2, stream=False, operation="chief"):
    async def send(self, request):
        return await reply(request)

    async def count(_):
        pass

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    settings = Settings(data_dir=tmp_path, model="fixture", base_url=URL, stream=stream,
                        max_retries=retries, timeout=timeout)
    async with chat_completions(settings, operation, count) as complete:
        return await complete(messages=MESSAGES, max_tokens=32768)


@pytest.mark.parametrize("status", [408, 409, 425, 500, 502, 503, 504])
async def test_bounded_retry_releases_slot_and_keeps_exact_input(monkeypatch, tmp_path, status):
    calls = []
    sent = asyncio.Event()

    async def reply(request):
        calls.append(request.content)
        sent.set()
        if len(calls) == 3:
            return httpx.Response(200, json=ANSWER)
        return httpx.Response(status, headers={"Retry-After-MS": "60"})

    task = asyncio.create_task(call(monkeypatch, tmp_path, reply))
    await asyncio.wait_for(sent.wait(), 1)
    with ModelSlots(tmp_path, 1).try_acquire() as slot:
        assert slot.is_locked and len(calls) == 1
    assert (await task).choices[0].message.content == "grounded"
    assert len(calls) == 3 and len(set(calls)) == 1


@pytest.mark.parametrize("status,body", [
    (401, {"error": {"message": "bad token"}}), (400, {"error": {"code": "bad_option"}}),
    (422, {"detail": "invalid JSON mode"}), (403, {}), (404, {}),
    (429, {"error": {"code": "insufficient_quota"}}), (503, {"error": "offline"}),
])
async def test_no_retry_for_permanent_errors_or_excessive_wait(monkeypatch, tmp_path, status, body):
    calls = []

    async def reply(request):
        calls.append(request)
        return httpx.Response(status, headers={"retry-after": "90000"}, json=body)

    with pytest.raises(APIStatusError) as caught:
        await asyncio.wait_for(call(monkeypatch, tmp_path, reply), timeout=2)
    assert caught.value.status_code == status and len(calls) == 1
    assert rate_limit_delay(httpx.Response(429, text="quota exhausted")) is None


async def test_persistent_rate_limit_cannot_stack_with_sdk_retries(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(retry, "MAX_RATE_RETRIES", 2)

    async def reply(request):
        calls.append(request.content)
        return httpx.Response(429, headers={"retry-after": "0.05"})

    with pytest.raises(APIStatusError) as caught:
        await asyncio.wait_for(call(monkeypatch, tmp_path, reply, retries=5), timeout=2)
    assert caught.value.status_code == 429 and len(calls) == 3
    assert not list(tmp_path.rglob("*.tmp"))


def test_sync_retry_budget_and_max_wait(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(retry, "MAX_WAIT_SECONDS", 1)

    def reply(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, headers={"retry-after": ".05"})
        return httpx.Response(429, headers={"retry-after": "3600"})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        ModelSlots(tmp_path, 1).attach(client, max_retries=2)
        assert client.post(URL, json={}).status_code == 429
    assert len(calls) == 2


@pytest.mark.parametrize("kind", ["bad_json", "bad_message", "disconnect", "read_timeout"])
async def test_bad_envelope_or_io_error_then_success(tmp_path, monkeypatch, kind):
    attempts = []
    monkeypatch.setattr(retry.random, "uniform", lambda *_: .05)

    async def reply(request):
        attempts.append(request)
        if len(attempts) > 1:
            return httpx.Response(200, json=ANSWER)
        if kind == "bad_json":
            return httpx.Response(200, text="<html>proxy failure")
        if kind == "bad_message":
            return httpx.Response(200, json={"choices": [{"message": []}]})
        if kind == "disconnect":
            raise httpx.RemoteProtocolError("partial body")
        raise httpx.ReadTimeout("timeout")

    assert (await call(monkeypatch, tmp_path, reply)).choices[0].message.content == "grounded"
    assert len(attempts) == 2


async def test_continuous_sse_heartbeats_cannot_hold_a_slot_forever(tmp_path, monkeypatch):
    closed = asyncio.Event()

    class Forever(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(.005)
                yield b": keepalive\n\n"

        async def aclose(self):
            closed.set()

    async def reply(_):
        return httpx.Response(200, stream=Forever())

    with pytest.raises(APITimeoutError):
        await asyncio.wait_for(call(monkeypatch, tmp_path, reply, timeout=.06, retries=0, stream=True), 2)
    assert closed.is_set()
    with ModelSlots(tmp_path, 1).request():
        pass


def test_sync_stream_has_deadline_even_with_continuous_bytes(tmp_path):
    import time

    class Heartbeats(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(20):
                time.sleep(.005)
                yield b": keepalive\n\n"

    with httpx.Client(timeout=.03, transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Heartbeats()))) as client:
        attach_streaming(client)
        ModelSlots(tmp_path, 1).attach(client, max_retries=0)
        with pytest.raises(httpx.ReadTimeout):
            client.post(URL, json={})


async def test_slot_admission_deadline_does_not_send(tmp_path, monkeypatch):
    slots = ModelSlots(tmp_path, 1)
    monkeypatch.setattr(retry, "MAX_WAIT_SECONDS", .1)
    with slots.request():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail("sent"))) as client:
            slots.attach_async(client)
            with pytest.raises(httpx.PoolTimeout):
                await asyncio.wait_for(client.post(URL, json={}), 1)


async def test_reduce_reservation_preserves_request_and_never_rewrites_evidence(tmp_path, monkeypatch):
    bodies = []

    async def reply(request):
        bodies.append(json.loads(request.content))
        if bodies[-1]["max_tokens"] > 2048:
            return httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})
        return httpx.Response(200, json=ANSWER)

    assert (await call(monkeypatch, tmp_path, reply, retries=0)).choices[0].message.content == "grounded"
    assert [b.pop("max_tokens") for b in bodies] == [32768, 4096, 2048]
    assert all(b == bodies[0] and b["messages"] == MESSAGES for b in bodies)
