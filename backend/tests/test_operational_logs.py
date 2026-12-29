import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from tracelens.config import Settings
from tracelens.log_query import main as query, read_events
from tracelens.main import create_app
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.request_log import complete_chat
from tracelens.observability import LOG_NAME, ServiceLog, log_event, log_scope, worker_log_environment
from test_chief import chief_answer
from test_trajdebug import pipeline_trace, provider  # noqa: F401


def wait_for_job(client, task_id, run_id, trace_id):
    route = f"/api/tasks/{task_id}/runs/{run_id}/traces/{trace_id}"
    deadline = monotonic() + 15
    while monotonic() < deadline:
        job = client.get(route).json()["job"]
        if job is not None and job["status"] in {"completed", "failed"}:
            return job
        sleep(0.05)
    pytest.fail("The background job did not finish")


def test_deep_diagnosis_joins_api_jobs_workers_and_models(tmp_path, provider, monkeypatch):
    monkeypatch.delenv("TRACELENS_LOG_DIR", raising=False)
    endpoint, calls, state = provider
    state.update(critical_step=1, extra_request_reply=chief_answer)
    app = create_app(Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", api_key="fixture-auth", max_retries=0))
    trace = pipeline_trace()
    trace_id = app.state.store.add_trace(trace)["id"]
    with TestClient(app) as client:
        response = client.post("/api/tasks?private=private-query", json={"name": "private-task-name", "trace_ids": [trace_id],
                               "start": True, "prompt_language": "en", "diagnosis_mode": "deep"})
        assert response.status_code == 200, response.text
        task_id, run_id = (response.json()[key] for key in ("task_id", "run_id"))
        job = wait_for_job(client, task_id, run_id, trace_id)
        assert job["status"] == "completed", job["error"]
        assert all(run["status"] == "completed" for run in job["result"]["engine_runs"].values())
    events = list(read_events(tmp_path / "logs"))
    created = next(item for item in events if item["event"] == "task.created")
    assert created["request_id"] == response.headers["x-request-id"]
    assert created["task_id"] == task_id and created["run_id"] == run_id
    by_job = [item for item in events if item.get("job_id") == job["id"]]
    assert {item["run_id"] for item in by_job} == {run_id}
    assert {item["trace_id"] for item in by_job} == {trace_id}
    assert {item["task_id"] for item in by_job} == {task_id}
    assert all("request_id" not in item for item in by_job)
    finished = [item for item in by_job if item["event"] == "model.request.finished"]
    assert len(finished) == len(calls)
    assert {item["operation"] for item in finished} == {"trajdebug", "agentdebugx", "chief"}
    synthesis = next(item for item in by_job if item["event"] == "synthesis.finished")
    assert synthesis["strategy"] == "lightweight_v1" and synthesis["explanation_status"] == "reused"
    assert synthesis["request_count"] == 0 and synthesis["outcome"] == "completed"
    assert {item["http_status"] for item in finished} == {200}
    assert {item["input_tokens"] for item in finished} == {10}
    assert {item["output_tokens"] for item in finished} == {5}
    assert len({item["model_request_id"] for item in finished}) == len(finished)
    assert all(item["model_call_id"] and item["request_bytes"] > 0 and item["duration_ms"] >= 0 for item in finished)
    assert {item["stage"] for item in finished if item["operation"] == "chief"} == {"stage_" + str(i) for i in range(1, 7)}
    for engine in ("trajdebug", "agentdebugx"):
        process = next(item for item in by_job if item["event"] == "worker.spawned" and item["engine"] == engine)
        assert {item["pid"] for item in finished if item["operation"] == engine} == {process["worker_pid"]}
    output = (tmp_path / "logs" / LOG_NAME).read_text(encoding="utf-8")
    for private in ("private-task-name", "private-query", "fixture-auth", "issue_refund()", "SECRET_GOLD"):
        assert private not in output


def test_413_reports_model_stage_bytes_and_provider_request_id(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("TRACELENS_LOG_DIR", raising=False)
    sizes = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            if json.loads(body)["messages"][0]["content"].startswith("Analyze the supplied run"):
                sizes.append(len(body))
            reply = b'{"error":{"message":"private-provider-response"}}'
            self.send_response(413)
            self.send_header("X-Request-ID", "gateway-413-id")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        app = create_app(Settings(data_dir=tmp_path, base_url=f"http://127.0.0.1:{server.server_port}/v1",
                                  model="fixture", api_key="private-provider-key", max_retries=0))
        trace_id = app.state.store.add_trace(pipeline_trace())["id"]
        with TestClient(app) as client:
            task = client.post("/api/tasks", json={"name": "413", "trace_ids": [trace_id], "start": True,
                                                  "prompt_language": "en", "diagnosis_mode": "standard"}).json()
            job = wait_for_job(client, task["task_id"], task["run_id"], trace_id)
            assert job["status"] == "failed"
        assert query(["--log-dir", str(tmp_path / "logs"), "--job-id", job["id"], "--operation", "chief",
                      "--http-status", "413"]) == 0
        logs = capsys.readouterr().out.splitlines()
        [failure] = [json.loads(line) for line in logs]
        assert failure["stage"] == "stage_1" and failure["request_bytes"] == sizes[0]
        assert failure["provider_request_id"] == "gateway-413-id"
        assert failure["level"] == "WARNING"
        log_text = (tmp_path / "logs" / LOG_NAME).read_text(encoding="utf-8")
        assert "private-provider-response" not in log_text
        assert "private-provider-key" not in log_text
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def test_transport_failures_have_no_exception_text_or_url(tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    service = ServiceLog(tmp_path / "test-logs", "INFO", 10000, 2, False)

    def reject(request):
        raise httpx.ConnectError("private-transport-error", request=request)

    with log_scope(service=service):
        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
            ModelSlots.for_settings(app.state.settings).attach_async(client, operation="playground", model="fixture")
            with pytest.raises(httpx.ConnectError):
                await client.post("https://private-host.invalid/private-path", json={"prompt": "private-prompt"})
    events = list(read_events(service.directory))
    assert [item["event"] for item in events] == ["model.request.started", "model.request.failed"]
    assert events[0]["model_request_id"] == events[1]["model_request_id"]
    assert events[1]["error_type"] == "ConnectError"
    assert "private-" not in (service.directory / LOG_NAME).read_text()


async def test_sdk_retries_share_call_id_and_hide_reflected_credentials(tmp_path):
    settings = Settings(data_dir=tmp_path)
    create_app(settings)
    service = ServiceLog(tmp_path / "test-logs", "INFO", 10000, 2, False)
    attempts = []

    def answer(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01", "x-request-id": "private-key"},
                                  json={"error": {"message": "temporary"}})
        return httpx.Response(200, headers={"x-request-id": "provider-result"}, json={
            "id": "response", "choices": [{"index": 0, "message": {"role": "assistant", "content": "private-content"},
                                           "finish_reason": "stop"}], "usage": {"prompt_tokens": 2, "completion_tokens": 3,
                                                                              "total_tokens": 5},
        })

    with log_scope(service=service):
        transport = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        ModelSlots.for_settings(settings).attach_async(transport, operation="fixture", model="fixture",
                                                       wait_on_rate_limit=False)
        async with AsyncOpenAI(base_url="https://local-fixture.invalid", api_key="private-key",
                               max_retries=1, http_client=transport) as client:
            extra = {"stream": True, "stream_options": {"include_usage": True}, "temperature": 0.2}
            await complete_chat(client, model="fixture", messages=[{"role": "user", "content": "private-input"}],
                                extra_body=extra)
    assert extra["stream"] and "stream_options" in extra
    for attempt in attempts:
        payload = json.loads(attempt.content)
        assert payload["stream"] is False and "stream_options" not in payload and payload["temperature"] == 0.2
    replies = [item for item in read_events(service.directory) if item["event"] == "model.request.finished"]
    assert [item["http_status"] for item in replies] == [429, 200]
    assert [item["retry_index"] for item in replies] == [0, 1]
    assert replies[0]["model_call_id"] == replies[1]["model_call_id"]
    assert replies[0]["model_request_id"] != replies[1]["model_request_id"]
    assert replies[1]["total_tokens"] == 5 and replies[1]["provider_request_id"] == "provider-result"
    assert "provider_request_id" not in replies[0]
    assert "private-" not in (service.directory / LOG_NAME).read_text()


def test_api_unexpected_exception_is_correlated_and_sanitized(tmp_path, monkeypatch):
    monkeypatch.delenv("TRACELENS_LOG_DIR", raising=False)
    app = create_app(Settings(data_dir=tmp_path))

    @app.get("/api/test-failure/{trace_id}")
    def broken(trace_id: str):
        raise RuntimeError("private-internal-error")

    trace_id = "a" * 32
    response = TestClient(app).get(f"/api/test-failure/{trace_id}?q=private-query", headers={"X-Request-ID": "arbitrary"})
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == response.json()["request_id"]
    events = list(read_events(tmp_path / "logs"))
    assert [item["event"] for item in events] == ["api.exception", "api.request"]
    for item in events:
        assert item["trace_id"] == trace_id
        assert item["route"] == "/api/test-failure/{trace_id}"
    assert events[0]["exception"][0]["type"] == "RuntimeError"
    assert "private-" not in (tmp_path / "logs" / LOG_NAME).read_text()


def test_log_rotation_query_and_worker_crash(tmp_path, capsys):
    service = ServiceLog(tmp_path, "INFO", 1024, 2, False)
    with log_scope(service=service, job_id="b" * 32):
        for sequence in range(25):
            log_event("test.rotation", attempt=sequence, raw="private-totally-unexpected")
        env = {**os.environ, **worker_log_environment()}
        process = subprocess.run([sys.executable, "-c", """
from tracelens.observability import worker_logging
with worker_logging():
    raise RuntimeError("private-child-error")
"""], env=env, capture_output=True, timeout=10)
    assert process.returncode != 0
    archives = list(tmp_path.glob(LOG_NAME + ".[0-9]*"))
    assert len(archives) == 2
    assert all(path.stat().st_size <= 1024 for path in [*archives, tmp_path / LOG_NAME])
    assert query(["--log-dir", str(tmp_path), "--job-id", "b" * 32, "--tail", "2"]) == 0
    output = capsys.readouterr().out
    assert "private-" not in output
    records = [json.loads(line) for line in output.splitlines()]
    assert records[0]["event"] == "test.rotation" and records[0]["attempt"] == 24
    assert records[1]["event"] == "worker.crashed" and records[1]["error_type"] == "RuntimeError"
