import asyncio
from email.utils import formatdate
import json
from threading import Lock
import time

import httpx
import pytest
from openai import AsyncOpenAI

from test_chief import chief_answer
from test_trace_quality import deepagent_pass
from test_trajdebug import pipeline_trace, provider
from tracelens.config import Settings
from tracelens.diagnosis.orchestrator import diagnose_trace
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.rate_limit import rate_limit_delay
from tracelens.model_runtime.request_log import complete_chat
from tracelens.log_query import read_events
from tracelens.observability import ServiceLog, log_scope
from tracelens.trajectories.ingest import parse_upload


def rpm_error():
    return {"detail": json.dumps({
        "error_code": "TM.00000007",
        "error_msg": json.dumps({
            "type": "RPM", "message": "The throttling threshold has been reached: policy over ratelimit,limit:40 times:1 minute",
        }),
    })}


@pytest.mark.parametrize("status", [400, 429])
def test_reads_the_nested_rpm_window_and_prioritizes_retry_after(status):
    now = 1_800_000_000
    assert rate_limit_delay(httpx.Response(status, json=rpm_error()), now=now) == 60
    response = httpx.Response(status, headers={"Retry-After": formatdate(now + 7, usegmt=True)}, json=rpm_error())
    assert rate_limit_delay(response, now=now) == 7
    response.headers["Retry-After"] = "2.5"
    assert rate_limit_delay(response, now=now) == 2.5
    response.headers["Retry-After"] = "invalid"
    response.headers["Retry-After-MS"] = "1700"
    assert rate_limit_delay(response, now=now) == 1.7


def test_distinguishes_quota_block_and_unrelated_errors_from_rpm():
    assert rate_limit_delay(httpx.Response(429, text="Too Many Requests")) == 60
    assert rate_limit_delay(httpx.Response(429, headers={"Retry-After": "1"},
        json={"error": {"code": "insufficient_quota", "message": "Out of credits"}})) is None
    assert rate_limit_delay(httpx.Response(403, json={"detail": "auth failed"})) is None
    assert rate_limit_delay(httpx.Response(413, json={"error": {"message": "Too large"}})) is None


def test_sync_worker_replays_buffered_request_without_sdk_retries(tmp_path):
    attempts = []

    def reply(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(400, headers={"Retry-After": "0.05"}, json=rpm_error())
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        ModelSlots(tmp_path, 1).attach(client)
        response = client.post("https://gateway.invalid/v1/chat/completions", json={"model": "fixture"})
    assert response.status_code == 200
    assert len(attempts) == 2 and attempts[0].content == attempts[1].content


async def test_sdk_continues_with_shared_cooldown_and_releases_slot(tmp_path):
    cooldown_duration = 0.25
    slots = ModelSlots(tmp_path, 1)
    throttle_response = asyncio.Event()
    responses = []
    service = ServiceLog(tmp_path / "logs", "INFO", 10000, 2, False)
    shared_auth = "Bearer fixture-key"

    def reply(request):
        auth = request.headers["authorization"]
        status = 200 if responses or auth != shared_auth else 429
        responses.append((auth, status, time.monotonic(), request.content))
        if status == 429:
            throttle_response.set()
            return httpx.Response(429, headers={"Retry-After": str(cooldown_duration)}, json=rpm_error())
        return httpx.Response(200, json={
            "id": "response", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                                          "finish_reason": "stop"}],
        })

    url = "https://gateway.invalid/v1"
    with log_scope(service=service):
        primary = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        ModelSlots(tmp_path, 1).attach_async(primary, operation="chief", model="fixture")
        async with (AsyncOpenAI(base_url=url, api_key="fixture-key", max_retries=0, http_client=primary) as sdk,
                    httpx.AsyncClient(transport=httpx.MockTransport(reply)) as other):
            slots.attach_async(other, operation="synthesis")
            first = asyncio.create_task(complete_chat(sdk, model="fixture", messages=[{"role": "user", "content": "Test"}]))
            await asyncio.wait_for(throttle_response.wait(), 2)
            same = asyncio.create_task(other.post(url + "/chat/completions", headers={"Authorization": shared_auth},
                                                  json={"model": "another-model"}))
            unaffected = await other.post(url + "/chat/completions", headers={"Authorization": "Bearer separate-key"},
                                          json={"model": "separate-model"})
            assert unaffected.status_code == 200
            assert not first.done() and not same.done()
            assert (await first).choices[0].message.content == "ok"
            assert (await same).status_code == 200

    initial, unrelated, *resumed = responses
    assert initial[:2] == (shared_auth, 429)
    assert unrelated[:2] == ("Bearer separate-key", 200)
    assert len(resumed) == 2 and all(result[2] - initial[2] >= cooldown_duration for result in resumed)
    assert any(result[3] == initial[3] for result in resumed)
    events = list(read_events(service.directory))
    paused, = [event for event in events if event["event"] == "model.rate_limited"]
    assert paused["retry_after_seconds"] == cooldown_duration and paused["operation"] == "chief"
    attempts = [event for event in events if event["event"] == "model.request.finished" and event["operation"] == "chief"]
    assert [event["http_status"] for event in attempts] == [429, 200]
    assert attempts[1]["rate_limit_retry"] == 1
    assert attempts[0]["model_call_id"] == attempts[1]["model_call_id"]


async def test_async_rate_limit_wait_is_cancellable_and_quota_returns_immediately(tmp_path):
    slots = ModelSlots(tmp_path, 1)
    responses = 0
    first_attempt = asyncio.Event()

    def reply(request):
        nonlocal responses
        responses += 1
        if request.url.host == "quota.invalid":
            return httpx.Response(429, json={"error": {"code": "insufficient_quota"}})
        first_attempt.set()
        return httpx.Response(429, headers={"Retry-After": "60"}, json=rpm_error())

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        slots.attach_async(client)
        task = asyncio.create_task(client.post("https://gateway.invalid/v1/chat/completions", json={}))
        await asyncio.wait_for(first_attempt.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        quota = await asyncio.wait_for(client.post("https://quota.invalid/chat/completions", json={}), 2)
        assert quota.status_code == 429
        assert responses == 2


@pytest.mark.parametrize("stream", [False, True])
async def test_four_engines_and_synthesis_resume_the_throttled_stage(tmp_path, provider, stream):
    endpoint, calls, state = provider
    prefixes = {
        "trajdebug": "You are an expert at identifying critical failure points",
        "agentdebugx": "You are an AI assistant tasked with analyzing agent conversation history",
        "chief": "Analyze the supplied run",
        "trace": "Use TRACE-S to assess",
        "synthesis": "You synthesize Agent",
    }
    throttled = {}
    guard = Lock()

    def override(request):
        system = request["messages"][0]["content"]
        engine = next((name for name, prefix in prefixes.items() if system.startswith(prefix)), None)
        if not engine:
            return None
        with guard:
            if engine not in throttled:
                throttled[engine] = request
                # The final TrajDebug stage must wait longer than its configured HTTP timeout.
                return 400, {"Retry-After": "1.2" if engine == "trajdebug" else "0.05"}, rpm_error()
        return None

    def answer(system, user):
        if "TRACE-S" in system:
            return {"efficiency": [], "recovery": [{"failure_id": "T3", "related_ids": ["T5"],
                    "verdict": "appropriate", "reason": "Retried the timed out request.", "suggestion": ""}]}
        return chief_answer(system, user)

    state.update(http_override=override, extra_request_reply=answer, critical_step=1)
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture",
                        max_retries=0, timeout=1, llm_concurrency=2, prompt_language="en", stream=stream)
    service = ServiceLog(tmp_path / "logs", "INFO", 200_000, 2, False)

    async def progress(*_):
        pass

    succeeded, = parse_upload(deepagent_pass(), "pass.json", workbench=True)
    with log_scope(service=service):
        failed_report, quality_report = await asyncio.wait_for(asyncio.gather(
            # Legacy synthesis always requests model arbitration, even on an aligned fixture.
            diagnose_trace(pipeline_trace(), settings, progress, mode="dual_chief"),
            diagnose_trace(succeeded, settings, progress, mode="deep"),
        ), 18)
    assert all(row["status"] == "completed" for row in failed_report["engine_runs"].values()), failed_report["engine_runs"]
    assert failed_report["attribution"]["critical_step"] == 1
    assert failed_report["synthesis"]["status"] == "completed"
    assert quality_report["algorithm"] == "TRACE-S"
    assert set(throttled) == set(prefixes)
    assert all(call["request"]["stream"] is stream for call in calls)
    if stream:
        assert all(call["headers"]["accept"] == "text/event-stream" for call in calls)
        events = [event for event in read_events(service.directory)
                  if event["event"] == "model.request.finished" and event["http_status"] == 200]
        assert {event["operation"] for event in events} >= {"trajdebug", "agentdebugx", "chief", "trace_assessment", "synthesis"}
        assert all(event["response_type"] == "stream" and event["total_tokens"] == 15 for event in events)
    assert all(request in [call["request"] for call in calls] for request in throttled.values())
