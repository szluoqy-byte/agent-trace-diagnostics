"""Exercise streaming at the connection, replay and HTTP transport boundaries."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from test_trajdebug import provider  # noqa: F401
from tracelens.config import Settings
from tracelens.evaluation import model as evaluation
from tracelens.log_query import read_events
from tracelens.main import create_app
from tracelens.model_runtime.chat import chat_completions
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.streaming import attach_async_streaming


PATH = "/api/model-configurations"
MODEL = {"name": "Stream", "model": "fixture", "base_url": "https://fixture.example/v1", "stream": True}


def event(delta, finish=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    return "data: " + json.dumps({"choices": [choice]}, ensure_ascii=False) + "\r\n\r\n"


@pytest.mark.parametrize("purpose", ["diagnosis", "playground"])
def test_connection_probes_before_and_after_saving_and_switching_mode(tmp_path, purpose, provider):
    endpoint, calls, _ = provider
    params = {"purpose": purpose}
    body = {**MODEL, "base_url": endpoint, "api_key": "private", "headers": {"X-Test": "tenant"},
            "request_parameters": {"temperature": 0.25}}
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    assert client.post(PATH + "/test", params=params, json=body).json() == {"ok": True}
    result = client.post(PATH, params=params, json=body)
    assert result.status_code == 201
    path = PATH + "/" + result.json()["id"]
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    assert client.get(PATH, params=params).json()["items"][0]["stream"] is True
    assert client.get(path, params=params).json()["stream"] is True
    assert client.post(path + "/test", params=params, json={}).json() == {"ok": True}
    assert client.post(path + "/test", params=params, json={"stream": False}).json() == {"ok": True}
    assert client.get(path, params=params).json()["stream"] is True
    edit = {key: body[key] for key in ("name", "model", "base_url")}
    assert client.put(path, params=params, json=edit).status_code == 200
    assert client.post(path + "/test", params=params).json() == {"ok": True}
    assert client.put(path, params=params, json={**edit, "stream": False}).status_code == 200
    assert client.get(path, params=params).json()["stream"] is False
    assert client.post(path + "/test", params=params).json() == {"ok": True}
    assert [call["request"]["stream"] for call in calls] == [True, True, False, True, False]
    for call in calls:
        assert call["request"]["temperature"] == 0.25
        assert call["headers"]["x-test"] == "tenant" and call["authorization"] == ["Bearer private"]
        if call["request"]["stream"]:
            assert call["headers"]["accept"] == "text/event-stream"
        assert call["request"].get("stream_options") == ({"include_usage": True} if call["request"]["stream"] else None)


@pytest.mark.parametrize("reply,hint", [
    ('{"choices":[{"message":{"content":"private-output"}}]}', "stream=true"),
    ("data: [DONE]\n\n", "分片格式"),
    ("data: {private-stream}\n\n", "分片格式"),
    (event({"content": "private-text"}), "提前中断"),
    (event({"content": "{}"}) + 'data: {"error":{"message":"private-error"}}\n\n', "错误"),
    ("event: error\ndata: private-input\n\n", "错误"),
    (event({"refusal": "private-refusal"}, "stop"), "拒答"),
    (event({"content": "private-text"}, "length"), "长度上限"),
    (event({"content": "private-text"}, "stop"), "回复正文"),
])
def test_invalid_streams_do_not_expose_provider_output(tmp_path, monkeypatch, reply, hint):
    monkeypatch.delenv("TRACELENS_LOG_DIR", raising=False)
    async def send(self, request):
        return httpx.Response(200, text=reply, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    result = client.post(PATH + "/test", json=MODEL)
    assert result.status_code == 502 and hint in result.json()["detail"]
    events = list(read_events(tmp_path / "logs"))
    assert any(e["event"] == "model.response_rejected" for e in events)
    assert "private-" not in result.text + json.dumps(events)


def test_playground_preview_and_fragmented_tool_call_stream(tmp_path, monkeypatch):
    calls = []
    stream = (
        "\ufeff: ping\r\n\r\n"
        'event: message\r\ndata: {"choices": [\r\ndata: {"index":0,"delta":{"role":"assistant"}}]}\r\n\r\n'
        + event({"reasoning_content": "hidden"})
        + event({"content": "正在", "tool_calls": [
            {"index": 1, "id": "call-B", "type": "function", "function": {"name": "sum", "arguments": "[1"}},
            {"index": 0, "id": "call-A", "type": "function", "function": {"name": "look", "arguments": '{"key":'}},
        ]})
        + event({"content": "查询", "tool_calls": [
            {"index": 0, "function": {"name": "up", "arguments": '"中文"}'}},
            {"index": 1, "function": {"arguments": ",2]"}},
        ]})
        + event({}, "tool_calls")
        + 'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":7}}\r\n\r\n'
        + "data: [DONE]\r\n\r\n"
    )

    class Fragments(httpx.AsyncByteStream):
        async def __aiter__(self):
            content = stream.encode()
            cutoff = content.index(b"data: [DONE]")
            for byte in content[:cutoff]:
                yield bytes([byte])
            yield content[cutoff:]
            pytest.fail("waited for more bytes after [DONE]")

    async def send(self, request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, stream=Fragments(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    connection = client.post(PATH + "?purpose=playground", json=MODEL).json()["id"]
    parameters = {"messages": [{"role": "user", "content": "test"}]}
    body = {"model_connection_id": connection, "parameters": parameters}
    preview = client.post("/api/playground/preview", json=body).json()["effective_parameters"]
    assert preview["stream"] is True and not calls
    result = client.post("/api/playground/run", json=body)
    assert result.status_code == 200, result.text
    answer = result.json()
    assert calls == [preview] == [answer["effective_parameters"]]
    assert answer["finish_reason"] == "tool_calls" and answer["usage"]["total_tokens"] == 19
    assert answer["raw_response"] == stream
    assert answer["message"] == {"content": "正在查询", "tool_calls": [
        {"type": "function", "id": "call-A", "function": {"name": "lookup", "arguments": '{"key":"中文"}'}},
        {"type": "function", "id": "call-B", "function": {"name": "sum", "arguments": "[1,2]"}},
    ]}


def test_offline_models_use_saved_transport_without_exposing_the_key(tmp_path, monkeypatch, provider):
    from tracelens._vendor.trajdebug.detector.utils.model import APIModel

    endpoint, calls, _ = provider
    settings = Settings(data_dir=tmp_path, model="environment", base_url=endpoint)
    client = TestClient(create_app(settings))
    assert client.put("/api/runtime-settings?scope=environment", json={"stream": True}).status_code == 200
    monkeypatch.setattr(evaluation, "Settings", lambda: Settings(data_dir=tmp_path))
    assert evaluation.evaluation_settings().stream is True
    body = {**MODEL, "base_url": endpoint, "make_default": True, "api_key": "private",
            "headers": {"X-Tenant": "offline"}}
    assert client.post(PATH, json=body).status_code == 201
    selected = evaluation.evaluation_settings()
    model = APIModel(str(tmp_path / "test.pkl"), selected.base_url, selected.model, selected.api_key)
    try:
        evaluation.configure_evaluation_model(model, selected)
        answer, usage = model.generate("fixture", return_usage=True)
        assert answer and usage["input_tokens"] == 10
        call, = calls
        assert call["request"]["stream"] is True and call["headers"]["x-tenant"] == "offline"
        assert "private" not in answer and "private" not in client.get(PATH).text
    finally:
        model.close()


async def test_sdk_retry_discards_partial_output_and_preserves_stream_mode(tmp_path, monkeypatch):
    attempts = []

    async def record(request):
        attempts.append(json.loads(request.content))

    async def send(self, request):
        text = (event({"content": "discard me"}) if len(attempts) == 1 else
                event({"content": "final"}) + event({}, "stop") + "data: [DONE]\n\n")
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    settings = Settings(data_dir=tmp_path, model="fixture", base_url=MODEL["base_url"], stream=True, max_retries=1)
    async with chat_completions(settings, "chief", record) as complete:
        result = await complete(messages=[{"role": "user", "content": "test"}])
    assert result.choices[0].message.content == "final" and result.usage is None
    assert len(attempts) == 2 and attempts[0] == attempts[1] and attempts[1]["stream"] is True


async def test_cancelling_an_open_stream_closes_response_and_releases_the_slot(tmp_path):
    slots = ModelSlots(tmp_path, 1)
    started, closed = asyncio.Event(), asyncio.Event()

    class Waiting(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event({"content": "partial"}).encode()
            started.set()
            await asyncio.Event().wait()

        async def aclose(self):
            closed.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Waiting()))) as client:
        attach_async_streaming(client)
        slots.attach_async(client)
        task = asyncio.create_task(client.post("https://fixture.invalid/v1/chat/completions", json={"stream": True}))
        await asyncio.wait_for(started.wait(), 2)
        assert slots.try_acquire() is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()
        slot = slots.try_acquire()
        assert slot is not None
        slot.release()
