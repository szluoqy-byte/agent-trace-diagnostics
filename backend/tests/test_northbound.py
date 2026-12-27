"""External batch ingest, including ordering, retries and all-or-nothing writes."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from tracelens.api import northbound
from tracelens.config import ROOT, Settings
from tracelens.main import create_app
from tracelens.trajectories import ingest

PATH = "/api/northbound/v1/traces/batch-import"
TEMPLATES = ROOT / "frontend/public/templates"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(Settings(data_dir=tmp_path)))


def record(trace_id):
    return {"traceId": trace_id, "id": "chat", "type": "GENERATION", "name": "答复",
            "input": [{"role": "user", "content": f"查询订单 {trace_id}"}],
            "output": {"role": "assistant", "content": "已发货"}}


def file(name):
    return "files", (name, (TEMPLATES / name).read_bytes())


def test_json_batch_defaults_order_and_originals(client, deepagent_template):
    deepagent_template.update(agent_version="native", outcome="succeeded")
    body = {"agent_version": " v1 ", "outcome": "failed", "items": [
        {"client_id": "job-1", "data": [record("A"), record("B")]},
        {"client_id": "job-2", "data": deepagent_template, "agent_version": "v2", "outcome": "failed"},
        {"data": record("C"), "agent_version": "v3", "outcome": "succeeded"},
        {"data": record("D"), "agent_version": "", "outcome": "unknown"},
    ]}
    response = client.post(PATH, json=body)
    assert response.status_code == 200 and response.headers["X-Request-ID"]
    result = response.json()
    assert (result["total"], result["added"], result["reused"]) == (5, 5, 0)
    rows = result["items"]
    assert [r["index"] for r in rows] == [0, 0, 1, 2, 3]
    assert [r["client_id"] for r in rows] == ["job-1", "job-1", "job-2", None, None]
    assert [r["source_task_id"] for r in rows] == ["A", "B", "inventory-check", "C", "D"]
    assert [r["agent_version"] for r in rows] == ["v1", "v1", "native", "v3", ""]
    assert [r["outcome"] for r in rows] == ["failed", "failed", "succeeded", "succeeded", "unknown"]
    assert all(r["status"] == "created" and not r["conflicts"] for r in rows)
    assert client.get(f"/api/traces/{rows[2]['trace_id']}/original").json() == deepagent_template
    assert {r["id"] for r in client.get("/api/traces").json()} == {r["trace_id"] for r in rows}
    assert client.app.state.store.jobs() == []


def test_files_share_workbench_identity_and_expansion_order(client):
    files = [file("otel-genai-batch-template.json"), file("gdeclaw-template.zip"), file("deepagent-template.json")]
    old = client.post("/api/import", files=files[:1]).json()["trace_ids"]
    response = client.post(PATH, files=files, data={"agent_version": "v2", "outcome": "failed"})
    assert response.status_code == 200
    result = response.json()
    assert (result["total"], result["added"], result["reused"]) == (4, 2, 2)
    a, b, archive, deep = result["items"]
    assert [a["trace_id"], b["trace_id"]] == old
    assert a["index"] == b["index"] == 0 and a["conflicts"] == b["conflicts"] == ["agent_version"]
    assert a["outcome"] == b["outcome"] == "failed"
    assert archive["index"] == 1 and archive["input_format"] == "gdeclaw"
    assert archive["agent_version"] == "v2" and deep["client_id"] is None
    assert client.get(f"/api/traces/{archive['trace_id']}/original").content == files[1][1][1]
    replay = client.post(PATH, json={"items": [{"data": json.loads(files[2][1][1])}]}).json()
    assert replay["added"] == 0 and replay["items"][0]["trace_id"] == deep["trace_id"]


def test_conflicts_apply_to_each_occurrence_and_retries_do_not_duplicate(client):
    item = {"client_id": "c1", "data": record("A"), "agent_version": "v1", "outcome": "failed"}
    body = {"items": [item, {**item, "client_id": "c2", "agent_version": "v2", "outcome": "succeeded"},
                      {**item, "data": record("B")}]}
    first = client.post(PATH, json=body).json()
    assert (first["total"], first["added"], first["reused"]) == (3, 2, 1)
    a, b, c = first["items"]
    assert a["trace_id"] == b["trace_id"] != c["trace_id"]
    assert [r["status"] for r in first["items"]] == ["created", "reused", "created"]
    assert a["conflicts"] == [] and b["conflicts"] == ["agent_version", "outcome"]
    assert b["agent_version"] == "v1" and b["outcome"] == "failed"
    retry = client.post(PATH, json={"items": body["items"][::-1]}).json()
    assert (retry["added"], retry["reused"]) == (0, 3)
    assert [r["trace_id"] for r in retry["items"]] == [c["trace_id"], a["trace_id"], a["trace_id"]]
    assert len(client.app.state.store.traces()) == 2


def test_racing_requests_only_create_one_capture(client):
    def ingest_once(_):
        return client.post(PATH, json={"items": [{"data": record("A")}]}).json()["items"][0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(ingest_once, range(2))
    assert a["trace_id"] == b["trace_id"]
    assert {a["status"], b["status"]} == {"created", "reused"}


def test_blocked_outcome_fill_rolls_back_preceding_inserts(client):
    existing = client.post(PATH, json={"items": [{"data": record("A")}]}).json()["items"][0]
    store = client.app.state.store
    store.enqueue(existing["trace_id"], "live")
    response = client.post(PATH, json={"outcome": "failed", "items": [{"data": record("B")}, {"data": record("A")}]})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "write_conflict"
    row, = store.traces()
    assert row["id"] == existing["trace_id"] and row["data"]["outcome"] == "unknown"


@pytest.mark.parametrize("bad,code", [
    ({"data": {"messages": [{"role": "user", "content": "private-content"}]}}, "invalid_trace"),
    ({"data": []}, "invalid_trace"),
    ({"data": "private-content"}, "invalid_request"),
    ({"data": record("B"), "agent_version": "未标注"}, "invalid_request"),
    ({"data": record("B"), "outcome": "private-content"}, "invalid_request"),
    ({"data": record("B"), "client_id": "x" * 129}, "invalid_request"),
    ({"data": record("B"), "private-content": 1}, "invalid_request"),
])
def test_reject_bad_item_without_writes_or_echoing_input(client, bad, code):
    response = client.post(PATH, json={"items": [{"data": record("A")}, bad]})
    assert response.status_code == 422 and "private-content" not in response.text
    detail = response.json()["detail"]
    assert detail["code"] == code and detail["index"] == 1
    assert client.app.state.store.traces() == []


def test_malformed_or_incomplete_requests_never_import_a_prefix(client):
    assert client.post(PATH, content="{}", headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.post(PATH, content="{", headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post(PATH, json={"items": []}).status_code == 422
    files = [file("deepagent-template.json"), ("files", ("bad.json", b""))]
    invalid = client.post(PATH, files=files)
    assert invalid.status_code == 422 and invalid.json()["detail"]["index"] == 1
    request = client.build_request("POST", PATH, files=files)
    truncated = request.read().rsplit(b"--", 2)[0]
    broken = client.post(PATH, content=truncated, headers={"Content-Type": request.headers["content-type"]})
    assert broken.status_code == 400 and broken.json()["detail"]["code"] == "invalid_body"
    assert client.post(PATH, files=files[:1], data={"outcome": "OK"}).status_code == 422
    assert client.post(PATH, files={"data": ("a.json", b"{}")}).status_code == 422
    assert client.app.state.store.traces() == []


def test_limits_apply_before_deduplication_and_across_inputs(client, monkeypatch):
    item = {"data": record("A")}
    assert client.post(PATH, json={"items": [item] * 51}).status_code == 413
    files = [file("deepagent-template.json")]
    assert client.post(PATH, files=files * 51).status_code == 413
    assert client.post(PATH, files=[file("otel-genai-batch-template.json")] * 26).status_code == 413
    client.app.state.settings.gdeclaw_import_max_bytes = 1
    assert client.post(PATH, files=files + [file("gdeclaw-template.zip")]).status_code == 413
    monkeypatch.setattr(ingest, "MAX_BATCH_BYTES", len(files[0][1][1]))
    assert client.post(PATH, files=files * 2).status_code == 413
    monkeypatch.setattr(ingest, "MAX_FILE_BYTES", 10)
    assert client.post(PATH, json={"items": [item]}).status_code == 413
    monkeypatch.setattr(northbound, "MAX_REQUEST_BYTES", 10)
    response = client.post(PATH, content=iter([b"12345", b"123456"]), headers={"Content-Type": "application/json"})
    assert response.status_code == 413 and response.json()["detail"]["code"] == "limit_exceeded"
    assert client.app.state.store.traces() == []


def test_token_checked_before_parsing_and_openapi_documents_both_encodings(tmp_path, monkeypatch):
    token = "northbound-test-secret"
    monkeypatch.setenv("TRACELENS_NORTHBOUND_TOKEN", token)
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        denied = client.post(PATH, content="invalid", headers=headers)
        assert denied.status_code == 401 and denied.headers["WWW-Authenticate"] == "Bearer"
        assert denied.json()["detail"]["code"] == "unauthorized"
    response = client.post(PATH, files=[file("deepagent-template.json")], headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    spec = client.get("/openapi.json")
    operation = spec.json()["paths"][PATH]["post"]
    assert operation["security"] == [{"NorthboundBearer": []}]
    assert operation["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith("/ImportErrorResponse")
    schemas = operation["requestBody"]["content"]
    assert schemas["multipart/form-data"]["schema"]["required"] == ["files"]
    assert schemas["application/json"]["schema"]["properties"]["items"]["items"]["required"] == ["data"]
    assert "#/$defs" not in json.dumps(schemas)
    example = client.post(PATH, json=schemas["application/json"]["example"], headers={"Authorization": f"Bearer {token}"})
    assert example.status_code == 200 and example.json()["added"] == 1
    assert token not in spec.text and token not in client.get("/api/config").text
    assert token not in repr(client.app.state.settings)
    assert client.get("/api/traces").status_code == 200
