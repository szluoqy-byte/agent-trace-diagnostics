"""Exercise real HTTPS handshakes against a private, self-signed model service."""

import shutil
import ssl
import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient

from test_chief import chief_answer
from test_trajdebug import pipeline_trace, serve_model
from tracelens.config import Settings
from tracelens.diagnosis.orchestrator import diagnose_trace
from tracelens.evaluation.model import configure_evaluation_model
from tracelens.main import create_app


@pytest.fixture
def private_model(tmp_path, monkeypatch):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("OpenSSL is required to generate the temporary HTTPS test certificate")
    monkeypatch.delenv("TRACELENS_MODEL_VERIFY_SSL", raising=False)
    cert, key = tmp_path / "server.pem", tmp_path / "server.key"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                   capture_output=True, check=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    yield from serve_model(context)


@pytest.mark.parametrize("stream", [False, True])
def test_private_https_new_saved_and_playground_connections(tmp_path, private_model, monkeypatch, stream):
    endpoint, calls, _ = private_model
    settings = Settings(data_dir=tmp_path, model="environment", base_url=endpoint, stream=stream)
    path = "/api/model-configurations"
    body = {"name": "Test", "model": "fixture", "base_url": endpoint, "stream": stream,
            "headers": {"X-Tenant": "old", "X-Api-Key": "stored-secret"}}
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/config").json()["model_verify_ssl"] is False
        assert client.post(path + "/environment/test").json() == {"ok": True}
        connection_ids = {}
        for purpose in ("diagnosis", "playground"):
            params = {"purpose": purpose}
            assert client.post(path + "/test", params=params, json=body).json() == {"ok": True}
            connection_ids[purpose] = client.post(path, params=params, json=body).json()["id"]
            saved = f"{path}/{connection_ids[purpose]}"
            headers = client.get(saved, params=params).json()["headers"]
            assert headers == {"X-Tenant": "old", "X-Api-Key": None}
            headers["X-Tenant"] = "new"
            assert client.put(saved, params=params, json={**body, "headers": headers}).is_success
            assert client.post(saved + "/test", params=params).json() == {"ok": True}
            assert calls[-1]["headers"]["x-tenant"] == "new"
            assert calls[-1]["headers"]["x-api-key"] == "stored-secret"

        run = {"model_connection_id": connection_ids["playground"],
               "parameters": {"messages": [{"role": "user", "content": "hi"}]}}
        assert client.post("/api/playground/run", json=run).is_success
        assert calls[-1]["headers"]["x-api-key"] == "stored-secret"
        assert len(calls) == 6 and all(call["request"]["stream"] == stream for call in calls)

        # The relaxation must not affect unrelated HTTPS clients. An explicit opt-in
        # also restores verification for probes and the actual Playground invocation.
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            httpx.get(endpoint, trust_env=False)
        monkeypatch.setenv("TRACELENS_MODEL_VERIFY_SSL", "true")
        assert client.get("/api/config").json()["model_verify_ssl"] is True
        assert client.post(path + "/test", json=body).status_code == 502
        assert client.post(f"{path}/{connection_ids['diagnosis']}/test").status_code == 502
        assert client.post("/api/playground/run", json=run).status_code == 502
        assert len(calls) == 6


@pytest.mark.parametrize("stream", [False, True])
async def test_private_https_engine_workers_shared_sdk_and_offline_evaluation(tmp_path, private_model, stream):
    from tracelens._vendor.trajdebug.detector.utils.model import APIModel

    endpoint, calls, state = private_model
    state.update(extra_request_reply=chief_answer, critical_step=1)
    settings = Settings(data_dir=tmp_path, model="fixture", base_url=endpoint, max_retries=0, stream=stream,
                        headers={"X-Tenant": "private"}, prompt_language="en")

    async def progress(*_):
        pass

    result = await diagnose_trace(pipeline_trace(), settings, progress, mode="deep")
    assert {name: run["status"] for name, run in result["engine_runs"].items()} == {
        "trajdebug": "completed", "agentdebugx": "completed", "chief": "completed",
    }
    model = APIModel(str(tmp_path / "evaluation.pkl"), endpoint, "fixture")
    try:
        configure_evaluation_model(model, settings)
        answer, usage = model.generate("fixture", return_usage=True)
        assert answer and usage["input_tokens"] == 10
    finally:
        model.close()
    assert all(call["request"]["stream"] == stream and call["headers"]["x-tenant"] == "private" for call in calls)
