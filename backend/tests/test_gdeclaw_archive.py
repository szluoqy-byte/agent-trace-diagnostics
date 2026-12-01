from gzip import compress
from io import BytesIO
import json
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
from fastapi.testclient import TestClient

from tracelens.config import ROOT, Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.diagnosis.input import to_unified
from tracelens.main import create_app
from tracelens.trajectories.execution_view import execution_view
from tracelens.trajectories.ingest import parse_upload


SYSTEM_REF = "system-prompt-" + "b" * 64 + ".j...<truncated>"
TOOLSET_REF = "toolset-" + "a" * 64 + ".json.gz"


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode()


def packed(entries):
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return output.getvalue()


def event(kind, seq, data, **fields):
    return {"type": kind, "seq": seq, "trace": "agent-run", "id": f"event-{seq}", "data": data, **fields}


@pytest.fixture
def archive():
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "fixture", "root_agent_id": "order-agent"},
        event("trace.started", 1, {"input": [{"role": "user", "content": "查询订单"}]}),
        event("model.call.started", 2, {"model": "fixture-model", "messages": [
            {"_trajectory_blob_ref": SYSTEM_REF, "role": "system", "message_meta": {"id": "metadata-kept"}},
        ], "toolset_ref": TOOLSET_REF, "model_config_ref": "model-config-" + "c" * 64 + ".js...<truncated>"}, call="llm"),
        event("tool.started", 3, {"tool_call_id": "lookup", "tool_name": "lookup", "input": {"order": 42}}),
        event("tool.completed", 4, {"tool_call_id": "lookup",
                                   "response": {"output": [{"type": "text", "text": {
                                       "_trajectory_blob_ref": "skill-text-" + "d" * 64 + ".json...<truncated>"}}]}}),
        event("message.observed", 5, {"message": {"role": "assistant", "content": {"_trajectory_blob_ref": "answer.json"}}}),
        event("context.input_changed", 6, {"removed_message_refs": ["missing-event"], "after_message_refs": [SYSTEM_REF]}),
        event("trace.completed", 7, {"messages": [{"message_event_id": "event-5"}], "status": "completed"}),
    ]
    entries = [
        ("run/events_template.jsonl", b"\n".join(map(encode, records))),
        ("run/_blobs/" + TOOLSET_REF, compress(encode([{"type": "function", "function": {"name": "lookup"}}]))),
        ("run/_blobs/system_template.json", encode({"role": "system", "content": "确认查询权限。",
                                                   "headers": {"authorization": "never-to-model"}})),
        ("run/_blobs/model_template.json", encode({"parameters": {"max_tokens": 1024}})),
        ("run/_blobs/skill_template.json", encode("订单已送达")),
        ("run/_blobs/answer.json", encode("订单 42 已送达")),
        ("run/_blobs/message_template.json", encode([{"type": "text", "text": "unlinked-history"}])),
        ("run/_blobs/attachment.bin", b"\x00\xff\x01"),
    ]
    return packed(entries), records, dict(entries)


def test_archive_resolves_transitive_payloads_and_keeps_every_original(archive):
    raw, records, entries = archive
    trace, = parse_upload(raw, "fixture.zip", workbench=True)
    source = trace.gdeclaw
    assert source.records == records and len(trace.messages) == len(records)
    assert source.archive.file_count == len(entries) and source.archive.blob_count == 7
    assert source.archive.referenced_files == 5 and source.archive.template_refs == 4
    assert source.archive.unresolved_refs == 1
    start = json.loads(trace.messages[2].content)
    assert start["event"]["data"]["messages"][0] == {
        "role": "system", "content": "确认查询权限。", "message_meta": {"id": "metadata-kept"},
    }
    assert start["event"]["data"]["model_config"]["parameters"]["max_tokens"] == 1024
    assert start["event"]["data"]["toolset"][0]["function"]["name"] == "lookup"
    assert {link["match"] for link in start["source_links"]} == {"exact", "template"}
    assert "never-to-model" not in trace.messages[2].content
    assert "unlinked-history" not in "\n".join(m.content for m in trace.messages)
    ctx = json.loads(trace.messages[6].content)["source_links"]
    assert any(link.get("first_step") == 2 for link in ctx)
    assert any(link["status"] == "missing_event" for link in ctx)
    assert json.loads(trace.messages[-1].content)["source_links"][0]["step"] == 5

    trace.outcome = "failed"
    for projected in (to_unified(trace)["messages"], to_chief(trace)["history"]):
        assert "确认查询权限" in projected[2]["content"]
    assert "确认查询权限" in to_agentdebugx(trace)["events"][2]["output"]
    view = execution_view(trace.model_dump())
    tool = next(call for call in view["calls"] if call["kind"] == "TOOL")
    assert tool["output"]["output"][0]["text"] == "订单已送达"
    assert tool["raw"]["records"][-1] == records[4]
    evidence, refs, stats = build_evidence(trace)
    assert evidence["efficiency_candidates"] == ["T1"]
    assert evidence["final_delivery"]["text"] == "订单 42 已送达"
    assert stats["delivery"]["reason"] == "completion_reference"
    assert refs["delivery"]["step"] == 5


def test_workbench_import_preview_and_exact_archive_download(tmp_path, archive):
    raw, records, entries = archive
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    files = {"files": ("bundle.zip", raw, "application/zip")}
    result = client.post("/api/import", files=files)
    assert result.status_code == 200, result.text
    trace_id, = result.json()["trace_ids"]
    assert client.post("/api/import", files=files).json()["trace_ids"] == [trace_id]
    info = client.get(f"/api/traces/{trace_id}").json()["data"]["gdeclaw"]
    assert info["archive"]["file_count"] == len(entries) and "content_base64" not in info["archive"]
    bundle = client.get(f"/api/traces/{trace_id}/gdeclaw", params={"archive": True})
    assert bundle.headers["Content-Type"] == "application/zip" and bundle.content == raw
    assert [json.loads(line) for line in client.get(f"/api/traces/{trace_id}/gdeclaw").text.splitlines()] == records
    for name, original in entries.items():
        if "_blobs" in name:
            response = client.get(f"/api/traces/{trace_id}/gdeclaw/blob", params={"member": name})
            assert response.content == original
    assert client.get(f"/api/traces/{trace_id}/gdeclaw/blob", params={"member": "../unrelated"}).status_code == 404
    preview = client.post("/api/import/preview", files=files).json()
    assert preview["files"][0]["formats"] == ["gdeclaw"]
    saved = client.post("/api/tasks", json={"name": "GDEClaw ZIP", "preview_id": preview["id"], "unknown_outcome": "failed"})
    assert saved.status_code == 200, saved.text
    template = ROOT / "frontend/public/templates/gdeclaw-template.zip"
    example, = parse_upload(template.read_bytes(), template.name, workbench=True)
    assert example.gdeclaw.archive.resolved_refs == 2


@pytest.mark.parametrize("blobs_inside_folder", [True, False])
def test_workbench_imports_zip_with_an_explicit_outer_folder(tmp_path, archive, blobs_inside_folder):
    _, records, entries = archive
    folder = "会话归档 0000"
    blob_folder = f"{folder}/_blobs" if blobs_inside_folder else "_blobs"
    wrapped = packed([(f"{folder}/", b""), (f"{blob_folder}/", b""), *[
        (f"{folder}/{name.removeprefix('run/')}" if "_blobs/" not in name else
         f"{blob_folder}/{name.split('_blobs/', 1)[1]}", content)
        for name, content in entries.items()
    ]])
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    files = {"files": ("wrapped.zip", wrapped, "application/zip")}
    preview = client.post("/api/import/preview", files=files)
    assert preview.status_code == 200 and preview.json()["files"][0]["count"] == 1
    imported = client.post("/api/import", files=files)
    assert imported.status_code == 200, imported.text
    trace_id, = imported.json()["trace_ids"]
    detail = client.get(f"/api/traces/{trace_id}").json()["data"]
    assert detail["gdeclaw"]["archive"]["event_path"] == f"{folder}/events_template.jsonl"
    assert detail["gdeclaw"]["archive"]["referenced_files"] == 5
    assert len(detail["messages"]) == len(records)
    assert "确认查询权限" in detail["messages"][2]["content"]
    source = client.get(f"/api/traces/{trace_id}/gdeclaw/blob", params={"member": f"{blob_folder}/system_template.json"})
    assert source.content == entries["run/_blobs/system_template.json"]
    assert client.get(f"/api/traces/{trace_id}/gdeclaw?archive=true").content == wrapped


def test_nested_blob_references_are_resolved_without_overwriting_originals():
    header = {"type": "session.header", "seq": 0, "root_session_id": "fixture"}
    row = event("message.observed", 1, {"message": {
        "role": "user", "content": {"_trajectory_blob_ref": {"path": "_blobs/outer.json"}},
    }})
    raw = packed([
        ("events.jsonl", b"\n".join(map(encode, [header, row]))),
        ("_blobs/outer.json", encode([{"type": "text", "text": {"_trajectory_blob_ref": "body.json.gz"}}])),
        ("_blobs/body.json.gz", compress(encode("nested goal"))),
    ])
    trace, = parse_upload(raw, "nested.zip", workbench=True)
    assert trace.task_description == "nested goal" and trace.gdeclaw.archive.resolved_refs == 2
    assert trace.gdeclaw.records[-1] == row


def test_workbench_bounds_the_combined_expanded_archives(tmp_path, archive, monkeypatch):
    from tracelens.api import tasks, traces
    from tracelens.trajectories.adapters.gdeclaw_archive import archive_import_bytes

    raw, _, _ = archive
    entries = parse_upload(raw, "one.zip", workbench=True)
    limit = archive_import_bytes(entries) + 1
    monkeypatch.setattr(tasks, "MAX_EXPANDED_ARCHIVES_BYTES", limit)
    monkeypatch.setattr(traces, "MAX_EXPANDED_ARCHIVES_BYTES", limit)
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    files = [("files", ("one.zip", raw)), ("files", ("two.zip", raw))]
    assert client.post("/api/import", files=files).status_code == 413
    assert client.post("/api/import/preview", files=files).status_code == 413
    assert client.get("/api/traces").json() == []


@pytest.mark.parametrize("name", ["../events.jsonl", "/events.jsonl", "C:/events.jsonl", "events\\.jsonl"])
def test_zip_does_not_accept_unsafe_member_paths(name):
    with pytest.raises(ValueError, match="不安全"):
        parse_upload(packed([(name, b"{}")]), "invalid.zip", workbench=True)


def test_zip_rejects_symbolic_links():
    link = ZipInfo("events.jsonl")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError, match="不安全"):
        parse_upload(packed([(link, b"../../outside")]), "invalid.zip", workbench=True)
