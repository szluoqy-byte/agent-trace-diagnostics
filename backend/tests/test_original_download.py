"""Trace downloads are independent of display projections, diagnosis and edited outcomes."""

from copy import deepcopy
import json

import pytest
from fastapi.testclient import TestClient

from test_ams import msg, node
from tracelens.config import ROOT, Settings
from tracelens.main import create_app
from tracelens.trajectories.adapters.gdeclaw_adapter import convert_gdeclaw
from tracelens.trajectories.ingest import fingerprint, normalize, parse_upload
from tracelens.trajectories.models import AdapterSource


TEMPLATES = ROOT / "frontend" / "public" / "templates"
FILES = ["ams-noc-cowork-template.json", "ams-troubleshooting-template.json", "deepagent-template.json",
         "otel-genai-template.json", "gdeclaw-template.zip", "langfuse-template.json"]


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(Settings(data_dir=tmp_path)))


def upload(client, content, name="capture.json"):
    result = client.post("/api/import", files={"files": (name, content)})
    assert result.status_code == 200, result.text
    return result.json()["trace_ids"]


def download(client, trace_id, extension="json"):
    response = client.get(f"/api/traces/{trace_id}/original")
    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert "attachment" in disposition and disposition.endswith(f'.{extension}"')
    assert response.headers["cache-control"] == "no-store"
    media = {"json": "application/json", "jsonl": "application/x-ndjson", "zip": "application/zip"}
    assert response.headers["content-type"].startswith(media[extension])
    return response.content


@pytest.mark.parametrize("preview", [False, True])
def test_all_templates_roundtrip_after_restart_without_changing_detail_or_model_input(client, tmp_path, preview):
    files = [("files", (name, (TEMPLATES / name).read_bytes())) for name in FILES]
    if preview:
        result = client.post("/api/import/preview", files=files).json()
        assert len(result["rows"]) == len(files) and "original_file" not in str(result)
        task = client.post("/api/tasks", json={"name": "Originals", "preview_id": result["id"],
                                               "unknown_outcome": "failed", "unknown_outcome_deviation": "AFTER_IMPORT"})
        assert task.status_code == 200, task.text
        ids = [row["id"] for row in client.app.state.store.task_inputs(task.json()["task_id"])]
    else:
        ids = client.post("/api/import", files=files).json()["trace_ids"]
    reloaded = TestClient(create_app(Settings(data_dir=tmp_path)))
    for trace_id, (_, (name, content)) in zip(ids, files, strict=True):
        assert download(reloaded, trace_id, name.split(".")[-1]) == content
        assert "original_file" not in reloaded.get(f"/api/traces/{trace_id}").json()["data"]
        trace, = parse_upload(content, name, workbench=True)
        stored = reloaded.app.state.store.trace(trace_id)
        assert "original_file" not in stored["data"] and "original_file" not in trace.input_json()
        assert fingerprint(trace) == stored["hash"]
    with reloaded.app.state.store.connect() as db:
        assert db.execute("SELECT count(*) FROM trace_originals").fetchone()[0] == len(FILES) - 1
        assert db.execute("SELECT count(*) FROM gdeclaw_archives").fetchone()[0] == 1


def test_utf16_original_survives_reimport_and_business_edits_then_is_deleted(client):
    document = json.loads((TEMPLATES / FILES[0]).read_bytes())
    raw = (json.dumps(document, ensure_ascii=False, indent=4) + "\r\n").encode("utf-16")
    trace_id, = upload(client, raw)
    assert client.patch(f"/api/trace-library/{trace_id}/outcome",
                        json={"outcome": "failed", "outcome_deviation": "REVIEW_ONLY"}).status_code == 200
    assert upload(client, json.dumps(document).encode(), "other.json") == [trace_id]
    assert download(client, trace_id) == raw
    assert client.delete(f"/api/traces/{trace_id}").status_code == 200
    assert client.app.state.store.original_file(trace_id) is None
    assert client.get(f"/api/traces/{trace_id}/original").status_code == 404


@pytest.mark.parametrize("workflow", [False, True])
def test_ams_jsonl_preserves_source_order_snapshots_and_session_boundary(client, workflow):
    def row(session, text, start):
        messages = [msg("user", 10, "hello", session=session), msg("reply", 11, text, session=session, parent="user")]
        return node(session, start, "hello", *messages) if workflow else {"outputs": {"output": messages}}

    rows = [row("one", "结束", 30), row("two", "another session", 20), row("one", "开始", 10)]
    if workflow:
        rows.append(node("one", 5, "hello"))
    contents = "\n".join(json.dumps(item, ensure_ascii=False) for item in rows).encode()
    first, second = upload(client, contents, "events.jsonl")
    for trace_id, expected in [(first, [rows[0], *rows[2:]]), (second, [rows[1]])]:
        raw = download(client, trace_id, "jsonl")
        assert [json.loads(line) for line in raw.splitlines()] == expected
        assert upload(client, raw, "selected.jsonl") == [trace_id]


def test_deepagent_batch_returns_native_envelope_without_sibling_trace(client):
    document = json.loads((TEMPLATES / "deepagent-template.json").read_bytes())
    spans = document["result"]["spans"]
    other = [{**span, "trace_id": "other", "tag": "other only"} for span in spans]
    document["result"]["spans"] = spans + other
    first, second = upload(client, json.dumps(document).encode())
    for trace_id, expected in [(first, spans), (second, other)]:
        raw = download(client, trace_id)
        assert json.loads(raw) == {**document, "result": {**document["result"], "spans": expected}}
        assert upload(client, raw) == [trace_id]


@pytest.mark.parametrize("include_genai", [False, True])
def test_otel_filters_mixed_scope_including_skipped_non_genai_traces(client, include_genai):
    envelope = json.loads((TEMPLATES / "otel-genai-template.json").read_bytes())
    resource = envelope["resourceSpans"][0]
    scope = resource["scopeSpans"][0]
    scope["schemaUrl"] = "scope-version"
    resource["schemaUrl"] = "resource-version"
    expected = deepcopy(envelope)
    other = [{**span, "traceId": "b" * 32, "name": "other only"} for span in scope["spans"]]
    if not include_genai:
        for span in other:
            span["attributes"] = []
    scope["spans"].extend(other)
    ids = upload(client, json.dumps(envelope).encode())
    assert len(ids) == 1 + int(include_genai)
    assert json.loads(download(client, ids[0])) == expected
    for trace_id in ids:
        assert upload(client, download(client, trace_id)) == [trace_id]


@pytest.mark.parametrize("filename", FILES[:4])
def test_historical_rows_without_file_bytes_have_reimportable_native_records(client, filename):
    trace, = parse_upload((TEMPLATES / filename).read_bytes(), filename)
    assert trace.original_file is None
    trace_id = client.app.state.store.add_trace(trace)["id"]
    downloaded = download(client, trace_id)
    rebuilt, = parse_upload(downloaded, "restored.json", workbench=True)
    assert fingerprint(rebuilt) == fingerprint(trace)
    assert "original_file" not in json.loads(downloaded)


def test_historical_otel_restores_jsonl_envelopes_and_span_order(client):
    source = json.loads((TEMPLATES / "otel-genai-template.json").read_bytes())
    scope = source["resourceSpans"][0]["scopeSpans"][0]
    spans = scope["spans"]
    rows = []
    for parts in (spans[1:][::-1], spans[:1]):
        envelope = deepcopy(source)
        envelope["resourceSpans"][0]["scopeSpans"][0]["spans"] = parts
        rows.append(envelope)
    trace, = parse_upload("\n".join(map(json.dumps, rows)).encode(), "events.jsonl")
    trace_id = client.app.state.store.add_trace(trace)["id"]
    result = [json.loads(line) for line in download(client, trace_id, "jsonl").splitlines()]
    assert [row["resourceSpans"][0]["scopeSpans"][0]["spans"] for row in result] == [spans[1:][::-1], spans[:1]]


def test_historical_gdeclaw_without_zip_and_message_only_or_uninstalled_adapter(client):
    store = client.app.state.store
    records = [{"type": "session.header", "seq": 0, "root_session_id": "sample"},
               {"type": "trace.started", "seq": 1, "data": {"input": "开始"}}]
    events, = convert_gdeclaw(records, "events.jsonl")
    trace_id = store.add_trace(events)["id"]
    assert [json.loads(line) for line in download(client, trace_id, "jsonl").splitlines()] == records

    message = normalize({"messages": [{"role": "user", "content": "请求原文"}], "outcome": "failed",
                         "context": "上下文", "source": "/must/not/be/read.json"})
    message.outcome_deviation = "POST_RUN_ONLY"
    for trace in (message, message.model_copy(update={
            "input_format": "old_plugin", "adapter_source": AdapterSource(payload={"note": "only in source"})})):
        trace_id = store.add_trace(trace)["id"]
        raw = download(client, trace_id)
        content = json.loads(raw)
        assert content["messages"] == trace.model_dump()["messages"] and content["context"] == "上下文"
        assert b"POST_RUN_ONLY" not in raw and b"/must/not/be/read" not in raw
        if trace.adapter_source:
            assert content["adapter_source"]["payload"] == trace.adapter_source.payload


def test_mixed_file_never_downloads_another_format(client):
    records = [json.loads((TEMPLATES / file).read_bytes()) for file in FILES[:4]]
    rows = [row for data in records for row in (data if isinstance(data, list) else [data])]
    ids = upload(client, json.dumps(rows).encode())
    assert len(ids) == 4
    for trace_id in ids:
        content = download(client, trace_id)
        assert upload(client, content) == [trace_id]


def test_single_otlp_capture_keeps_empty_scope_and_exact_file_bytes(client):
    document = json.loads((TEMPLATES / "otel-genai-template.json").read_bytes())
    document["resourceSpans"][0]["scopeSpans"].append({"scope": {"name": "no-spans"}, "spans": []})
    raw = json.dumps(document, ensure_ascii=False, indent=4).encode()
    trace_id, = upload(client, raw)
    assert download(client, trace_id) == raw


def test_older_message_only_import_does_not_require_missing_spans_for_reading(client):
    trace, = parse_upload((TEMPLATES / "deepagent-template.json").read_bytes(), "historical.json")
    trace_id = client.app.state.store.add_trace(trace.model_copy(update={"deepagent": None}))["id"]
    path = f"/api/traces/{trace_id}"
    assert client.get(path + "/execution").json()["calls"] == []
    assert client.get(path + "/conversation").status_code == 200
    assert client.get(f"/api/playground/traces/{trace_id}").json()["selected_span"] is None
    assert json.loads(download(client, trace_id))["messages"] == trace.model_dump()["messages"]
