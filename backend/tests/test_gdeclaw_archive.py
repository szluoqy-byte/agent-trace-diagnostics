from gzip import compress
from io import BytesIO
import json
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from tracelens.config import ROOT, Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.assessment import Assessment
from tracelens.diagnosis.engines.trace.evidence import MAX_EVIDENCE_BYTES, build_evidence
from tracelens.diagnosis.engines.trace.runner import assess_process_quality
from tracelens.diagnosis.evidence import locate_quote
from tracelens.trajectories.adapters.gdeclaw_input import project_failure_trace
from tracelens.diagnosis.input import to_unified
from tracelens.main import create_app
from tracelens.trajectories.adapters.gdeclaw import convert_gdeclaw
from tracelens.trajectories.adapters.gdeclaw_blobs import BlobResolver
from tracelens.trajectories.gdeclaw_reader import read_gdeclaw
from tracelens.trajectories.gdeclaw_view import archived_event_packet, performance_steps, step_performance
from tracelens.trajectories.ingest import parse_upload

from test_trajdebug import provider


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
    assert len(trace.messages) == len(records)
    assert source.archive.file_count == len(entries) and source.archive.blob_count == 7
    assert source.archive.referenced_files == 5 and source.archive.indexed
    data = trace.model_dump()
    with read_gdeclaw(data["gdeclaw"]) as reader:
        assert [reader.raw(i) for i in range(1, len(records) + 1)] == records
    assert "确认查询权限" not in trace.messages[2].content
    start = archived_event_packet(data, 2)["event"]
    assert start["data"]["messages"][0] == {
        "role": "system", "content": "确认查询权限。", "message_meta": {"id": "metadata-kept"},
    }
    assert start["data"]["model_config"]["parameters"]["max_tokens"] == 1024
    assert start["data"]["toolset"][0]["function"]["name"] == "lookup"
    assert "never-to-model" not in json.dumps(start)
    assert "unlinked-history" not in "\n".join(m.content for m in trace.messages)
    ctx = archived_event_packet(data, 6)["event"]["data"]
    assert ctx["after_messages"][0]["content"] == "确认查询权限。"
    assert ctx["removed_messages"] == [{"_gdeclaw_unavailable": "missing_event"}]
    assert archived_event_packet(data, 7)["event"]["data"]["messages"] == [
        {"message": {"role": "assistant", "content": "订单 42 已送达"}},
    ]
    history = "\n".join(m.content for m in trace.messages)
    for locator in (SYSTEM_REF, TOOLSET_REF, "_trajectory_blob_ref", "model_config_ref", "toolset_ref",
                    "source_links", "message_event_id", "first_step"):
        assert locator not in history

    trace.outcome = "failed"
    projected, snapshot = project_failure_trace(trace)
    assert "确认查询权限。" in projected.messages[2].content
    assert "订单已送达" in projected.messages[4].content
    assert "never-to-model" not in projected.messages[2].content
    assert locate_quote("订单已送达", projected, preferred=4)["field_path"] == "/data/response"
    assert snapshot["messages"][4]["content"] == projected.messages[4].content
    for output in (to_unified(projected)["messages"], to_chief(projected)["history"]):
        assert [row["content"] for row in output] == [m.content for m in projected.messages]
    assert [row.get("input", row.get("output")) for row in to_agentdebugx(projected)["events"]] == [
        m.content for m in projected.messages
    ]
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
    calls = client.get(f"/api/traces/{trace_id}/execution").json()["calls"]
    summary = client.get(f"/api/traces/{trace_id}/execution?summary=true").json()
    assert [row["span_id"] for row in summary["calls"]] == [row["span_id"] for row in calls]
    assert all(not {"raw", "input", "output", "records"} & row.keys() for row in summary["calls"])
    assert next(link for link in summary["message_sources"] if link["step"] == 2)["event_type"] == "model.call.started"
    assert all("raw" not in call for call in calls)
    assert not any("_trajectory_blob_ref" in json.dumps(call) for call in calls)
    bundle = client.get(f"/api/traces/{trace_id}/gdeclaw", params={"archive": True})
    assert bundle.headers["Content-Type"] == "application/zip" and bundle.content == raw
    assert [json.loads(line) for line in client.get(f"/api/traces/{trace_id}/gdeclaw").text.splitlines()] == records
    packet_path = f"/api/traces/{trace_id}/gdeclaw/events"
    request = client.get(f"{packet_path}/2").json()["event"]["data"]
    assert request["toolset"][0]["function"]["name"] == "lookup"
    assert request["model_config"]["parameters"]["max_tokens"] == 1024
    reopened = client.get(f"{packet_path}/6").json()
    assert reopened["event"]["data"]["after_messages"][0]["content"] == "确认查询权限。"
    assert "references" not in reopened
    completion = client.get(f"{packet_path}/7").json()
    assert completion["event"]["data"]["messages"][0] == {
        "message": {"role": "assistant", "content": "订单 42 已送达"},
    }
    detail = client.get(f"/api/traces/{trace_id}").json()["data"]
    assert "订单 42 已送达" not in detail["messages"][7]["content"]
    assert client.get(f"{packet_path}/99").status_code == 404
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
    assert example.gdeclaw.archive.referenced_files == 2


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
    assert "确认查询权限" in client.get(f"/api/traces/{trace_id}/gdeclaw/events/2").text
    source = client.get(f"/api/traces/{trace_id}/gdeclaw/blob", params={"member": f"{blob_folder}/system_template.json"})
    assert source.content == entries["run/_blobs/system_template.json"]
    assert client.get(f"/api/traces/{trace_id}/gdeclaw?archive=true").content == wrapped


def test_nested_blob_references_are_resolved_without_overwriting_originals():
    header = {"type": "session.header", "seq": 0, "root_session_id": "fixture"}
    row = event("message.observed", 1, {"message": {
        "role": "user", "content": {"_trajectory_blob_ref": {"path": "_blobs/outer.json"}},
    }})
    repeated = event("context.input_changed", 2, {"after_message_refs": ["body.json.gz", "body.json.gz"],
                                                 "preview": {"content": "excerpt", "_trajectory_blob_ref": "body.json.gz"}})
    raw = packed([
        ("events.jsonl", b"\n".join(map(encode, [header, row, repeated]))),
        ("_blobs/outer.json", encode([{"type": "text", "text": {"_trajectory_blob_ref": "body.json.gz"}}])),
        ("_blobs/body.json.gz", compress(encode("nested goal"))),
    ])
    trace, = parse_upload(raw, "nested.zip", workbench=True)
    assert trace.task_description == "nested goal"
    with read_gdeclaw(trace.model_dump()["gdeclaw"]) as reader:
        assert [reader.raw(2), reader.raw(3)] == [row, repeated]
    result = archived_event_packet(trace.model_dump(), 2)["event"]["data"]
    assert result["after_messages"] == ["nested goal", "nested goal"]
    assert result["preview"] == {"content": "nested goal", "_gdeclaw_captured_fields": {"content": "excerpt"}}


def test_import_joins_only_unique_earlier_messages_from_the_same_trace():
    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "fixture"},
        event("message.observed", 4, {"message": {"role": "assistant", "content": "private-later"}}, id="later"),
        event("message.observed", 1, {"message": {"role": "user", "content": "private-cross-trace"}},
              id="elsewhere", trace="child"),
        event("message.observed", 2, {"message": {"role": "assistant", "content": "earlier"}}, id="answer"),
        event("trace.completed", 3, {"messages": [{"message_event_id": ref}
                                                 for ref in ("elsewhere", "later", "answer")]}),
    ]
    raw = packed([("events.jsonl", b"\n".join(map(encode, rows)))])
    trace, = parse_upload(raw, "fixture.zip", workbench=True)
    packet = archived_event_packet(trace.model_dump(), 3)
    assert packet["event"]["data"]["messages"] == [
        {"message": {"_gdeclaw_unavailable": "missing_event"}},
        {"message": {"_gdeclaw_unavailable": "missing_event"}},
        {"message": {"role": "assistant", "content": "earlier"}},
    ]
    assert "earlier" not in trace.messages[3].content


def snapshot_archive(content, *, model_response=None, trailing=(), status="completed", members=()):
    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "snapshot"},
        event("trace.started", 1, {"input": [{"role": "user", "content": "查询订单"}]}),
        event("message.observed", 2, {"message": {"role": "user", "content": "查询订单"}}),
        event("tool.started", 3, {"tool_call_id": "lookup", "tool_name": "lookup", "input": {"order": 42}}),
        event("tool.completed", 4, {"tool_call_id": "lookup", "response": {"status": "delivered"}}),
    ]
    if model_response is not None:
        rows.extend((event("model.call.started", 5, {"model": "fixture"}, call="llm"),
                     event("model.call.completed", 6, {"response": model_response}, call="llm")))
    message = {"role": "assistant", "content": content}
    rows.append(event("message.observed", 7, {"message": message}, id="snapshot-answer"))
    rows.extend(trailing)
    rows.append(event("trace.completed", 12, {"status": status, "messages": [
        {"message_event_id": "event-2"}, {"message_event_id": "snapshot-answer"},
    ]}))
    return packed([("run/events.jsonl", b"\n".join(map(encode, rows))),
                   *((f"run/_blobs/{name}", data) for name, data in members)])


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_kind", ["tool_call", "tool_call_response"])
async def test_trace_reads_only_delivery_tail_from_completed_snapshot(tmp_path, monkeypatch, tool_kind):
    old = "message-block-" + "a" * 64 + ".json.gz"
    tool = "message-block-" + "b" * 64 + ".json.gz"
    final = "message-block-" + "c" * 64 + ".json.gz"
    raw = snapshot_archive([{"_trajectory_block_ref": old}] * 200 + [
        {"_trajectory_block_ref": tool},
        {"_trajectory_block_ref": final, "type": "text", "text": "预览"},
    ], members=(
        (old, b"invalid history gzip"),
        (tool, compress(encode({"type": tool_kind, "name": "lookup"}))),
        (final, compress(encode({"type": "text", "text": "订单 42 已送达"}))),
    ))
    trace, = parse_upload(raw, "snapshot.zip", workbench=True)
    trace.outcome = "succeeded"
    reads = []
    original_read = BlobResolver.read

    def track_read(self, member):
        reads.append(member)
        return original_read(self, member)

    async def assess(evidence, references, settings, language, usage):
        assert evidence["final_delivery"]["text"] == "订单 42 已送达"
        assert evidence["efficiency_candidates"] == ["T1"]
        assert references["delivery"]["step"] == 5
        return Assessment(assessed_calls={"T1"})

    async def progress(*args):
        pass

    monkeypatch.setattr(BlobResolver, "read", track_read)
    monkeypatch.setattr("tracelens.diagnosis.engines.trace.runner.assess", assess)
    settings = Settings(data_dir=tmp_path, base_url="http://offline.test", api_key="unused-key", model="fixture")
    report = await assess_process_quality(trace, settings, progress)
    efficiency = report["process_quality"]["efficiency"]
    assert (efficiency["status"], efficiency["candidate_calls"], efficiency["assessed_calls"]) == ("completed", 1, 1)
    assert efficiency["delivery"]["reason"] == "completion_reference"
    assert reads == [f"run/_blobs/{final}", f"run/_blobs/{tool}"]

    packet = archived_event_packet(trace.model_dump(), 5)["event"]["data"]["message"]["content"]
    assert packet[0] == {"_gdeclaw_unavailable": "invalid_gzip"}
    assert packet[-2] == {"type": tool_kind, "name": "lookup"}
    assert packet[-1] == {"type": "text", "text": "订单 42 已送达",
                          "_gdeclaw_captured_fields": {"text": "预览"}}
    with read_gdeclaw(trace.model_dump()["gdeclaw"]) as reader:
        assert reader.raw(6)["data"]["message"]["content"][-1]["_trajectory_block_ref"] == final


@pytest.mark.parametrize(("tail", "finish", "later", "root_status", "reason"), [
    ("missing", "stop", "", "completed", "model_output"),
    ("missing", None, "", "completed", "external_reference"),
    ("missing", "length", "", "completed", "external_reference"),
    ("missing", "tool_calls", "", "completed", "external_reference"),
    ("missing", "stop", "tool", "completed", "external_reference"),
    ("missing", "stop", "unfinished_tool", "completed", "external_reference"),
    ("missing", "stop", "user", "completed", "no_candidate"),
    ("missing", "stop", "model", "completed", "external_reference"),
    ("missing", "length", "child_model", "completed", "external_reference"),
    ("missing", "stop", "", "failed", "failed_output"),
    ("tool_request", "stop", "", "completed", "intermediate"),
    ("inline", "stop", "tool", "completed", "completion_reference"),
    ("inline", "stop", "", "completed", "completion_reference"),
])
def test_trace_only_falls_back_to_a_verified_current_turn_model_terminal(tail, finish, later, root_status, reason):
    tool_request = {"type": "tool_call", "name": "lookup"}
    parts = [tool_request, {"type": "reasoning", "text": "查找订单"}]
    if tail == "missing":
        parts.append({"_trajectory_block_ref": "missing-block.json.gz"})
    elif tail == "inline":
        parts.append({"type": "text", "text": "来自快照的最终答复"})
    response = {"choices": [{"message": {"role": "assistant", "content": "来自模型的最终答复"}, "finish_reason": finish}]}
    trailing = {
        "tool": [event("tool.started", 8, {"tool_call_id": "verify"}),
                 event("tool.completed", 9, {"tool_call_id": "verify", "response": "done"})],
        "unfinished_tool": [event("tool.started", 8, {"tool_call_id": "verify"})],
        "user": [event("message.observed", 8, {"message": {"role": "user", "content": "再查询另一笔订单"}})],
        "model": [event("model.call.started", 8, {"model": "fixture"}, call="unfinished")],
        "child_model": [
            event("trace.started", 8, {}, trace="child", parent_trace="agent-run"),
            event("model.call.started", 9, {"model": "fixture"}, trace="child", call="child-model"),
            event("model.call.completed", 10, {"response": {"role": "assistant", "content": "子 Agent 输出",
                                                           "finish_reason": "stop"}}, trace="child", call="child-model"),
        ],
    }.get(later, [])
    raw = snapshot_archive(parts, model_response=response, trailing=trailing, status=root_status)
    trace, = parse_upload(raw, "snapshot.zip", workbench=True)
    evidence, _, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert stats["delivery"]["reason"] == reason
    if reason == "model_output":
        assert evidence["final_delivery"]["text"] == "来自模型的最终答复"
        assert stats["delivery"]["evidence"]["step"] == 6
    elif reason == "completion_reference":
        assert evidence["final_delivery"]["text"] == "来自快照的最终答复"
    else:
        assert evidence["final_delivery"] is None


def test_message_block_references_keep_original_positions_in_replay_and_diagnosis():
    from tracelens.api.playground import prepare_gdeclaw

    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "message-blocks"},
        event("model.call.started", 1, {"model": "fixture", "messages": [
            {"role": "user", "content": [{"_trajectory_block_ref": "question.json.gz"}]},
        ]}, call="llm"),
        event("model.call.completed", 2, {"response": {"role": "assistant", "content": [
            {"_trajectory_block_ref": "answer.json.gz"}, {"_trajectory_block_ref": "not-a-block.json"},
            {"_trajectory_block_ref": "cycle.json"},
        ]}}, call="llm"),
    ]
    raw = packed([
        ("events.jsonl", b"\n".join(map(encode, rows))),
        ("_blobs/question.json.gz", compress(encode("请查询订单"))),
        ("_blobs/answer.json.gz", compress(encode({"type": "text", "text": "查询完成"}))),
        ("_blobs/not-a-block.json", encode(["not a single block"])),
        ("_blobs/cycle.json", encode({"_trajectory_block_ref": "cycle.json"})),
    ])
    trace, = parse_upload(raw, "blocks.zip", workbench=True)
    data = trace.model_dump()
    replay = prepare_gdeclaw({"title": trace.title, "data": data}, "gdeclaw-2")
    assert replay["parameters"]["messages"] == [{"role": "user", "content": [{"type": "text", "text": "请查询订单"}]}]
    response = archived_event_packet(data, 2)["event"]["data"]["response"]["content"]
    assert response == [{"type": "text", "text": "查询完成"}, {"_gdeclaw_unavailable": "invalid_block"},
                        {"_gdeclaw_unavailable": "nested_reference"}]
    assert [link["path"][-2:] for link in trace.gdeclaw.records[2]["_content_refs"]] == [
        [0, "_trajectory_block_ref"], [1, "_trajectory_block_ref"], [2, "_trajectory_block_ref"],
    ]
    trace.outcome = "failed"
    projected, _ = project_failure_trace(trace)
    assert projected.messages[2].step == 2 and "查询完成" in projected.messages[2].content


def test_non_recoverable_blob_positions_are_marked_without_file_locators():
    header = {"type": "session.header", "seq": 0, "root_session_id": "fixture"}
    locators = ["missing.json", "attachment.bin", "broken.json", "cycle.json"]
    row = event("tool.completed", 1, {"response": [{"_trajectory_blob_ref": name} for name in locators]})
    raw = packed([
        ("events.jsonl", b"\n".join(map(encode, [header, row]))),
        ("_blobs/attachment.bin", b"\x00\xff"),
        ("_blobs/broken.json", b"{"),
        ("_blobs/cycle.json", encode({"_trajectory_blob_ref": "cycle.json"})),
    ])
    trace, = parse_upload(raw, "fixture.zip", workbench=True)
    content = archived_event_packet(trace.model_dump(), 1)["event"]
    assert content["data"]["response"] == [
        {"_gdeclaw_unavailable": reason} for reason in ("missing", "binary", "invalid_json", "nested_reference")
    ]
    assert all(name not in json.dumps(content) for name in locators)
    with read_gdeclaw(trace.model_dump()["gdeclaw"]) as reader:
        assert reader.raw(2) == row


def test_import_indexes_repeated_messages_without_copying_bodies():
    mib = 1024 * 1024
    body = "x" * mib
    header = {"type": "session.header", "seq": 0, "root_session_id": "long-archive"}
    rows = [header, *(event("tool.completed", index, {"response": {"_trajectory_blob_ref": "body.json"}})
                          for index in range(1, 1001))]
    raw = packed([("events.jsonl", b"\n".join(map(encode, rows))), ("_blobs/body.json", encode(body))])
    trace, = parse_upload(raw, "long.zip", workbench=True)
    assert len(raw) < mib and trace.gdeclaw.archive.analysis_bytes < mib
    assert trace.gdeclaw.archive.referenced_files == 1
    assert archived_event_packet(trace.model_dump(), 1000)["event"]["data"]["response"] == body
    projected, snapshot = project_failure_trace(trace)
    assert len(snapshot["messages"]) == 1001
    assert sum(len(message.content) for message in projected.messages) < mib


def test_repeated_evidence_points_to_a_complete_excerpt_in_the_same_trace(monkeypatch):
    from tracelens.trajectories.adapters import gdeclaw_input

    monkeypatch.setattr(gdeclaw_input, "BODY_BYTES", 1280)
    text = "preserve this constraint in the model context " * 4
    message = {"role": "user", "content": text}
    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "dedup"},
        event("trace.started", 1, {"input": [message, *[{"role": "user", "content": str(i) * 100} for i in range(4)]]}),
        event("message.observed", 2, {"message": {"content": text, "role": "user", "name": None}}),
        event("model.call.started", 3, {"messages": [message]}),
        event("message.observed", 4, {"message": message}, trace="child"),
    ]
    trace, = parse_upload(packed([("events.jsonl", b"\n".join(map(encode, rows)))]),
                          "dedup.zip", workbench=True)
    projected, snapshot = project_failure_trace(trace)
    assert 1 in snapshot["deferred_steps"]
    assert text not in projected.messages[1].content
    assert text in projected.messages[2].content
    assert "[0] from step #2 /data/message" in projected.messages[3].content
    assert text in projected.messages[4].content


def test_context_links_preserve_order_without_copying_prior_messages():
    body = "user contract and unchanged context"
    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "context"},
        event("message.observed", 1, {"message": {"role": "user", "content": body}}),
        event("context.input_changed", 2, {"reason": "context changed",
                                          "removed_message_refs": ["missing"], "after_message_refs": ["event-1", "new.json"]}),
        event("context.compaction.skipped", 3, {"changed": False, "messages": [
            {"message_event_id": "event-1"}], "before_count": 1, "after_count": 1,
        }),
        event("trace.completed", 4, {"messages": [{"message_event_id": "event-1"}], "status": "completed"}),
    ]
    raw = packed([("events.jsonl", b"\n".join(map(encode, rows))),
                  ("_blobs/new.json", encode({"role": "system", "content": "new constraint"}))])
    trace, = parse_upload(raw, "context.zip", workbench=True)
    projected, snapshot = project_failure_trace(trace)
    assert body in projected.messages[1].content
    assert all(body not in message.content for message in projected.messages[2:])
    changed = projected.messages[2].content
    assert '"source_step":1' in changed and "new constraint" in changed and "missing_event" in changed
    assert 2 in snapshot["deferred_steps"]
    assert projected.messages[3].content.endswith("context unchanged (changed=false)")
    assert '"source_step":1' in projected.messages[4].content
    assert archived_event_packet(trace.model_dump(), 4)["event"]["data"]["messages"][0]["message"]["content"] == body


def test_failure_projection_filters_wrapped_fields_and_compacts_context_without_changing_replay():
    from tracelens.api.playground import prepare_gdeclaw

    messages = [{"role": "system", "content": "Use the current permissions"},
                *[{"role": "user", "content": f"Context item {i}"} for i in range(5)]]
    tools = [{"type": "function", "function": {"name": "lookup", "description": "Find an order"}}]
    first = {"request": {"model": "fixture", "messages": messages, "tools": tools}, "unrelated_dump": "debug-only"}
    second = {"request": {"model": "fixture", "messages": [*messages, {"role": "user", "content": "New requirement"}],
                          "tools": tools, "temperature": 0.2}}
    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "wrapped"},
        event("trace.started", 1, {"goal": "Check an order"}),
        event("model.call.started", 2, {"_trajectory_blob_ref": "wrapped.json"}, call="first"),
        event("model.call.completed", 3, {"response": {"role": "assistant", "content": "First output"}}, call="first"),
        event("model.call.started", 4, second, call="second"),
        event("model.call.completed", 5, {"response": {"role": "assistant", "content": "Second output"}}, call="second"),
        event("file_changes.summary", 6, {"file_count": 0}),
        event("file_changes.summary", 7, {"file_count": 0, "snapshot_rolled_back": True}),
        event("context.compaction.skipped", 8, {"changed": False, "response": {"error": "compaction error"}}),
    ]
    raw = packed([("events.jsonl", b"\n".join(map(encode, rows))), ("_blobs/wrapped.json", encode(first))])
    trace, = parse_upload(raw, "wrapped.zip", workbench=True)
    projected, _ = project_failure_trace(trace)
    assert [(item.step, item.source_step) for item in projected.messages] == [
        (item.step, item.source_step) for item in trace.messages
    ]
    assert "debug-only" not in projected.messages[2].content
    assert archived_event_packet(trace.model_dump(), 2)["event"]["data"]["unrelated_dump"] == "debug-only"
    delta = projected.messages[4].content
    assert delta.count("Repeated context") == 1 and "[0–5] from step #2 /data/request/messages/0…/5" in delta
    assert "New requirement" in delta and "Context item 4" not in delta
    assert "Repeated captured tools" in delta and "/data/request/temperature\n0.2" in delta
    assert locate_quote("New requirement", projected, preferred=4, exact_step=True)["field_path"] == "/data/request/messages/6"
    assert projected.messages[6].content.endswith("no file changes")
    assert "/data/snapshot_rolled_back\ntrue" in projected.messages[7].content
    assert "recorded error" in projected.messages[8].content and "compaction error" in projected.messages[8].content
    original_replay = prepare_gdeclaw({"title": trace.title, "data": trace.model_dump()}, "gdeclaw-5")
    projected_replay = prepare_gdeclaw({"title": trace.title, "data": projected.model_dump()}, "gdeclaw-5")
    assert original_replay == projected_replay
    assert original_replay["parameters"]["messages"] == second["request"]["messages"]


def test_tool_projection_reuses_identical_payloads_only_within_the_same_call():
    arguments = {"id": 42}
    tool = {"tool_call_id": "reused", "tool_name": "lookup", "input": arguments}
    rows = [{"type": "session.header", "seq": 0, "root_session_id": "tool-dedup"},
            event("tool.queued", 1, tool), event("tool.started", 2, tool),
            event("tool.completed", 3, {**tool, "response": {"order": "confirmed"}, "state": "completed"}),
            event("tool.started", 4, tool)]
    trace, = convert_gdeclaw(rows, "tool.jsonl")
    projected, _ = project_failure_trace(trace)
    assert '{"id":42}' in projected.messages[1].content
    assert all("Repeated captured input from step #1" in projected.messages[step].content for step in (2, 3))
    assert "/data/state\ncompleted" in projected.messages[3].content and "confirmed" in projected.messages[3].content
    assert '{"id":42}' in projected.messages[4].content


async def test_trace_efficiency_separates_archive_budget_from_json_failures(tmp_path, provider):
    url, calls, state = provider
    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "coverage"},
        event("trace.started", 1, {"input": [{"role": "user", "content": "查询订单"}]}),
        event("message.observed", 2, {"message": {"role": "tool", "content": "较早事件中的工具证据"}}),
    ]
    for number in range(1, 115):
        tool = {"tool_call_id": str(number), "tool_name": "lookup"}
        arguments = {"order": number}
        response = {"order": number}
        if 19 <= number <= 26:
            arguments["context"] = "y" * 800 + "长入参尾部"
            response["details"] = "x" * 1200 + "长返回尾部"
        elif number == 27:
            response = json.dumps({"details": {"_trajectory_blob_ref": "complete.json"}})
        elif number == 28:
            response["details"] = {"message_event_id": "event-2"}
        elif 29 <= number <= 31:
            response["details"] = {"_trajectory_blob_ref": "unavailable.json"}
        elif number == 32:
            response["details"] = "超长" * MAX_EVIDENCE_BYTES
        rows.extend([
            event("tool.started", number * 2 + 1, {**tool, "input": arguments}),
            event("tool.completed", number * 2 + 2, {**tool, "state": "completed", "response": response}),
        ])
    rows.append(event("trace.completed", 231, {"output": "订单查询已完成", "status": "completed"}))
    trace, = parse_upload(packed([("events.jsonl", b"\n".join(map(encode, rows))),
                                 ("_blobs/complete.json", encode("归档中的完整工具证据"))]), "coverage.zip", workbench=True)
    trace.outcome = "succeeded"
    requested = []
    assessed_payloads = {}

    def reply(_system, user):
        batch = json.loads(user)
        assert len(user.encode()) <= MAX_EVIDENCE_BYTES
        candidates = batch["efficiency_candidates"]
        requested.append(candidates)
        assessed_payloads.update({key: batch["tool_calls"][key] for key in candidates})
        if candidates[0] == "T7" and len(candidates) == 6:
            return '{"efficiency":['
        if candidates[0] == "T10":
            return '{"efficiency":['
        return '\ufeff```json\r\n{"efficiency":[],"recovery":[]}\r\n```'

    async def progress(*_):
        pass

    state["extra_request_reply"] = reply
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture")
    report = await assess_process_quality(trace, settings, progress)
    efficiency = report["process_quality"]["efficiency"]
    assert (efficiency["tool_calls"], efficiency["candidate_calls"], efficiency["assessed_calls"]) == (114, 60, 57)
    assert efficiency["model_invalid_json"] == efficiency["model_unassessed"] == 3
    assert efficiency["score"] is None
    coverage = efficiency["coverage"]
    assert [coverage[key] for key in ("inspected_calls", "unexpanded_payload", "complete_calls", "partial_payload",
                                      "truncated_payload", "unavailable_payload")] == [64, 50, 60, 4, 1, 3]
    assert requested[:4] == [[f"T{number}" for number in group] for group in
                             (range(1, 7), range(7, 13), range(7, 10), range(10, 13))]
    assert len(assessed_payloads) == 60 and "T32" not in assessed_payloads
    assert "T114" in assessed_payloads
    for number in range(19, 27):
        row = assessed_payloads[f"T{number}"]
        assert "长入参尾部" in row["arguments"] and "长返回尾部" in row["result"] and not row["content_truncated"]
    assert "归档中的完整工具证据" in assessed_payloads["T27"]["result"]
    assert "较早事件中的工具证据" in assessed_payloads["T28"]["result"]
    assert report["usage"]["requests"] == len(calls)


def test_tool_evidence_removes_only_verified_wrapper_duplicates():
    skill = "unique tool result " * 35
    execution = {"exit_code": 1, "status": "error", "timed_out": False}
    response = {
        "type": "tool_result", "name": "lookup", "state": "provider_finished",
        "output": [{"type": "text", "text": skill}],
        "metadata": {"gdeclaw_skill_invocation_origin": {"markdown": skill, "version": "test"},
                     "validation": {"warning": "important detail"}},
    }
    assert len(json.dumps(response, separators=(",", ":"))) > 950
    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "tool"},
        event("tool.started", 1, {"tool_call_id": "one", "tool_name": "lookup", "input": {"order": 42}}),
        event("tool.completed", 2, {"tool_call_id": "one", "tool_name": "lookup", "state": "completed",
                                    "execution": execution, "response": response}),
    ]
    trace, = parse_upload(packed([("events.jsonl", b"\n".join(map(encode, rows)))]), "tool.zip", workbench=True)
    trace.outcome = "succeeded"
    evidence, _, stats = build_evidence(trace)
    result = json.loads(evidence["tool_calls"]["T1"]["result"])
    assert stats["efficiency_coverage"]["partial_payload"] == 0
    assert result["output"][0]["text"] == skill and result["state"] == "provider_finished"
    assert "name" not in result and result["metadata"]["gdeclaw_skill_invocation_origin"] == {"version": "test"}
    assert result["metadata"]["validation"]["warning"] == "important detail"
    assert archived_event_packet(trace.model_dump(), 2)["event"]["data"]["response"] == response

    from tracelens.trajectories.adapters.gdeclaw import tool_evidence_result

    distinct = {**execution, "status": "provider_failed"}
    annotated = {**response, "metadata": {"shell_execution": execution, "error": distinct,
                                         "gdeclaw_skill_invocation_origin": {"markdown": "unique metadata"}}}
    compact = tool_evidence_result(annotated, execution=execution)
    assert compact["metadata"] == {"error": distinct, "gdeclaw_skill_invocation_origin": {"markdown": "unique metadata"}}
    assert tool_evidence_result(annotated, execution={**execution, "exit_code": True}) == annotated


def test_gdeclaw_performance_is_available_per_step_and_separate_from_all_engine_inputs(tmp_path):
    business_input = {"duration_ms": "customer field"}
    execution = {"status": "error", "exit_code": 2, "timed_out": False, "duration_ms": 711}
    result = {"type": "tool_result", "name": "lookup", "state": "failed", "duration_ms": 711,
              "output": {"duration_ms": "business result"}, "metadata": {"shell_execution": execution,
              "duration_ms": 711, "validation": {"warning": "source warning"}}}
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "performance"},
        event("trace.started", 1, {"goal": "Look up the expected result"}),
        event("model.call.started", 2, {"model": "example-model", "messages": [{"role": "user", "content": "Look up"}]},
              call="model"),
        event("model.call.completed", 3, {"_trajectory_blob_ref": "capture.json"}, call="model"),
        event("tool.started", 4, {"tool_name": "lookup", "tool_call_id": "first", "queue_ms": 0,
                                  "input": business_input, "arguments": business_input}),
        event("tool.error", 5, {"tool_name": "lookup", "tool_call_id": "first", "state": "failed",
                                "duration_ms": 711, "execution": execution, "response": result, "output": result}),
        event("tool.started", 6, {"tool_name": "lookup", "tool_call_id": "retry", "input": business_input}),
        event("tool.completed", 7, {"tool_name": "lookup", "tool_call_id": "retry", "response": "recovered"}),
        event("trace.completed", 8, {"output": "final answer", "status": "completed"}),
    ]
    capture = {"duration_ms": 250, "ttft_ms": 40, "generation_ms": 210, "tps": 24.5,
               "attempts": {"attempt_count": 2, "retry_count": 1, "attempt_duration_ms": 230},
               "usage": {"input_tokens": 4, "total_input_tokens": 25, "cached_input_tokens": 21,
                         "completion_tokens": 5, "total_tokens": 30},
               "response": {"role": "assistant", "content": "Trying the lookup", "finish_reason": "tool_calls",
                            "usage": {"total_tokens": 30}}}
    raw = packed([("events.jsonl", b"\n".join(map(encode, records))), ("_blobs/capture.json", encode(capture))])
    trace, = parse_upload(raw, "performance.zip", workbench=True)
    trace.outcome = "failed"
    projected, _ = project_failure_trace(trace)
    unified = to_unified(projected)["messages"]
    agentdebugx = to_agentdebugx(projected)["events"]
    chief = to_chief(projected)["history"]
    for contents in ([row["content"] for row in unified],
                     [row.get("input", row.get("output")) for row in agentdebugx],
                     [row["content"] for row in chief]):
        assert len(contents) == len(records)
        assert "example-model" in contents[2] and "/data/model\n" not in contents[2]
        assert "Trying the lookup" in contents[3] and "finish_reason" in contents[3]
        assert "tokens" not in contents[3] and "duration_ms" not in contents[3]
        assert "customer field" in contents[4] and "/data/arguments" not in contents[4]
        assert "lookup" in contents[5] and "/data/tool_name" not in contents[5]
        assert "/data/output\n" not in contents[5] and "shell_execution" not in contents[5]
        assert all(term in contents[5] for term in ("exit_code", "timed_out", "source warning", "business result"))
        assert "711" not in contents[5]

    evidence, _, _ = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert "T2" in evidence["recovery_candidates"]["T1"]
    first = evidence["tool_calls"]["T1"]
    assert "duration_ms" not in first
    assert first["execution"] == {"status": "error", "exit_code": 2, "timed_out": False}
    assert json.loads(first["arguments"]) == business_input
    assert json.loads(first["result"])["output"] == result["output"]
    assert json.loads(first["result"])["metadata"] == {"validation": {"warning": "source warning"}}
    assert evidence["final_delivery"]["text"] == "final answer"

    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    trace_id, = client.post("/api/import", files={"files": ("performance.zip", raw, "application/zip")}).json()["trace_ids"]
    path = f"/api/traces/{trace_id}"
    assert client.get(f"{path}/execution").json()["performance_steps"] == [3, 4, 5]
    events = f"{path}/gdeclaw/events"
    assert client.get(f"{events}/3/performance").json() == {
        "duration_ms": 250, "ttft_ms": 40, "generation_ms": 210, "attempt_duration_ms": 230, "tps": 24.5,
        "attempt_count": 2, "retry_count": 1, "input_tokens": 25, "output_tokens": 5, "cached_input_tokens": 21,
        "total_tokens": 30,
    }
    assert client.get(f"{events}/4/performance").json() == {"queue_ms": 0}
    assert client.get(f"{events}/5/performance").json() == {"duration_ms": 711}
    assert client.get(f"{events}/8/performance").json() == {}
    assert client.get(f"{events}/9/performance").status_code == 404
    assert client.get(f"{events}/3").json()["event"]["data"] == capture
    assert client.get(f"{path}/gdeclaw", params={"archive": True}).content == raw
    older_index = trace.model_dump()
    for record in older_index["gdeclaw"]["records"]:
        record.pop("_has_performance")
    assert 3 in performance_steps(older_index)
    assert step_performance(older_index, 3)["ttft_ms"] == 40


def test_workbench_bounds_the_combined_expanded_archives(tmp_path, archive):
    from tracelens.trajectories.adapters.gdeclaw_archive import archive_import_bytes

    raw, _, _ = archive
    entries = parse_upload(raw, "one.zip", workbench=True)
    limit = archive_import_bytes(entries) + 1
    client = TestClient(create_app(Settings(data_dir=tmp_path, gdeclaw_import_max_bytes=limit)))
    files = [("files", ("one.zip", raw)), ("files", ("two.zip", raw))]
    for endpoint in ("/api/import", "/api/import/preview"):
        response = client.post(endpoint, files=files)
        assert response.status_code == 413
        assert "导入数据超过容量上限" in response.json()["detail"]
    assert client.get("/api/traces").json() == []
    assert client.post("/api/import", files=files[:1]).status_code == 200


def test_playground_replays_the_selected_invocation_and_downloads_full_packets(tmp_path):
    header = {"type": "session.header", "seq": 0, "root_session_id": "replay"}
    records = [
        header,
        event("model.call.started", 1, {"messages": [{"role": "user", "content": "first"}]}, call="reuse"),
        event("model.call.completed", 2, {"response": {"role": "assistant", "content": "first-output"}}, call="reuse"),
        event("model.call.started", 3, {"messages": [{"role": "user", "content": "before-retry"}]}, call="reuse"),
        event("model.call.started", 4, {"messages": [
            {"role": "system", "content": {"_trajectory_blob_ref": "policy.json"}},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "lookup", "input": {"id": 42}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "result"}]},
        ], "toolset": [{"type": "function", "function": {"name": "lookup"}}],
            "model_config": {"parameters": {"max_tokens": 500, "provider_specific": True}}}, call="reuse"),
        event("model.call.completed", 5, {"stream": {"chunks": [
            {"choices": [{"index": 0, "delta": {"content": "after-"}}]},
            {"choices": [{"index": 0, "delta": {"content": "retry"}, "finish_reason": "stop"}]},
        ]}}, call="reuse"),
    ]
    body = "policy\n" * 13000
    raw = packed([("events.jsonl", b"\n".join(map(encode, records))), ("_blobs/policy.json", encode(body))])
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    trace_id, = client.post("/api/import", files={"files": ("replay.zip", raw)}).json()["trace_ids"]
    endpoint = f"/api/playground/traces/{trace_id}"
    selected = client.get(endpoint).json()
    assert [call["id"] for call in selected["calls"]] == ["gdeclaw-2", "gdeclaw-4"]
    first = client.get(endpoint, params={"span_id": "gdeclaw-2"}).json()
    assert first["original_output"]["message"]["content"] == "first-output"
    assert selected["capture"]["mode"] == "reconstructed"
    assert "provider_specific" in selected["capture"]["unsupported"]
    params = selected["parameters"]
    assert params["messages"][0]["content"] == body
    assert params["messages"][1]["tool_calls"][0]["function"]["arguments"] == '{"id": 42}'
    assert params["messages"][2] == {"role": "tool", "tool_call_id": "t1", "content": "result"}
    assert params["max_tokens"] == 500 and params["tools"][0]["function"]["name"] == "lookup"
    assert selected["original_output"]["message"]["content"] == "after-retry"
    assert selected["original_output"]["reconstructed"]
    request = {"span_id": "gdeclaw-4", "direction": "request"}
    page = client.get(endpoint + "/packet", params=request).json()
    next_page = client.get(endpoint + "/packet", params={**request, "offset": page["next_offset"]}).json()
    original = client.get(endpoint + "/packet", params={**request, "download": True})
    assert page["body"] + next_page["body"] == original.text
    assert original.json()["messages"][0]["content"] == body


def test_playground_large_output_preview_renders_text_blocks(tmp_path):
    text = "订单已确认。\n" * 10000
    response = {"role": "assistant", "content": [{"type": "output_text", "text": text}]}
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "large-playground"},
        event("model.call.started", 1, {"messages": [{"role": "user", "content": "Confirm"}]}, call="long"),
        event("model.call.completed", 2, {"response": response}, call="long"),
    ]
    raw = packed([("events.jsonl", b"\n".join(map(encode, records)))])
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    trace_id, = client.post("/api/import", files={"files": ("large.zip", raw)}).json()["trace_ids"]
    endpoint = f"/api/playground/traces/{trace_id}"
    replay = client.get(endpoint).json()
    original = replay["original_output"]
    assert original["partial"] and original["message"] == {"content": text[:64000]}
    full = client.get(endpoint + "/packet", params={
        "span_id": replay["selected_span"], "direction": "output", "download": True,
    })
    assert full.json()["response"] == response


@pytest.mark.parametrize("file_type", ["jsonl", "zip"])
def test_playground_uses_the_captured_messages_before_and_after_compaction(tmp_path, monkeypatch, file_type):
    developer = {"role": "developer", "content": "固定开发者指令"}
    initial_system = {"role": "system", "content": [{"type": "text", "text": "压缩前指令"}]}
    old_turn = {"role": "user", "content": "已被压缩的早期历史"}
    summary = {"role": "user", "content": "实际带入第二次调用的会话摘要"}
    tool_call = {"role": "assistant", "tool_calls": [{"type": "function", "id": "t1", "function": {
        "name": "lookup", "arguments": '{"id":42}',
    }}]}
    tool_result = {"role": "tool", "tool_call_id": "t1", "content": "工具调用结果"}
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "compact-playground"},
        event("model.call.started", 1, {
            "messages": [developer, initial_system, old_turn], "messages_count": 3,
            "system_instructions": "压缩前指令",
        }, call="before"),
        event("model.call.completed", 2, {"response": {"role": "assistant", "content": "压缩前输出"}}, call="before"),
        event("context.compaction.completed", 3, {"summary": "压缩事件记录的摘要", "messages": [old_turn]}),
        event("message.observed", 4, {"message": summary}),
        event("model.call.started", 5, {
            "request": {"model": "recorded", "system": "当前系统指令", "temperature": 0.3,
                        "messages": [{"role": "user", "message_event_id": "event-4", "content": "采集时的预览"},
                                     tool_call, tool_result]},
            "messages": [old_turn], "messages_count": 4, "system_instructions": "过时的外围指令",
            "toolset": [{"type": "function", "function": {"name": "old_tool"}}],
            "model_config": {"parameters": {"max_tokens": 100}},
        }, call="after"),
        event("model.call.completed", 6, {"response": {"role": "assistant", "content": "压缩后输出"}}, call="after"),
    ]
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    if file_type == "zip":
        raw = packed([("events.jsonl", b"\n".join(map(encode, records)))])
        trace_id, = client.post("/api/import", files={"files": ("compaction.zip", raw)}).json()["trace_ids"]
    else:
        trace, = convert_gdeclaw(records, "compaction.jsonl")
        trace_id = app.state.store.add_trace(trace)["id"]
    endpoint = f"/api/playground/traces/{trace_id}"
    first = client.get(endpoint, params={"span_id": "gdeclaw-2"}).json()
    assert first["parameters"]["messages"] == [developer, initial_system, old_turn]
    assert first["original_output"]["message"]["content"] == "压缩前输出"
    latest = client.get(endpoint).json()
    assert latest["selected_span"] == "gdeclaw-6"
    assert latest["capture"]["mode"] == "captured"
    assert latest["original_output"]["message"]["content"] == "压缩后输出"
    expected = {"messages": [{"role": "system", "content": "当前系统指令"}, summary, tool_call, tool_result],
                "temperature": 0.3}
    assert latest["parameters"] == expected
    packet = client.get(endpoint + "/packet", params={"span_id": "gdeclaw-6", "direction": "request",
                                                     "download": True}).json()
    assert packet["system"] == "当前系统指令"

    play = app.state.store.model_connections.add(name="Debug", model="playground-model",
                                                 base_url="https://playground.example/v1", api_key="", purpose="playground")
    sent = []

    def provider(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    original = httpx.AsyncClient
    monkeypatch.setattr("tracelens.api.playground.httpx.AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    response = client.post("/api/playground/run", json={"model_connection_id": play, "parameters": latest["parameters"]})
    assert response.status_code == 200, response.text
    assert sent == [{**expected, "model": "playground-model", "stream": False, "max_tokens": 2048}]


def test_playground_leaves_uncaptured_or_unresolved_messages_empty(tmp_path):
    system = {"role": "system", "content": "已采集的系统消息"}
    user = {"role": "user", "content": "另一条轨迹或调用的消息"}
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "partial-playground"},
        event("message.observed", 1, {"message": user}),
        event("message.observed", 2, {"message": user}, trace="other-run"),
        event("model.call.started", 3, {"messages": [system], "messages_count": 2}, call="short"),
        event("model.call.started", 4, {"messages": [
            system, {"role": "user", "message_event_id": "event-2", "content": "旧预览"},
        ]}, call="outside-scope"),
        event("model.call.started", 5, {"messages": [system, {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": {"_trajectory_blob_ref": "missing.json"}},
        ]}]}, call="missing-blob"),
    ]
    raw = packed([("events.jsonl", b"\n".join(map(encode, records)))])
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    trace_id, = client.post("/api/import", files={"files": ("partial.zip", raw)}).json()["trace_ids"]
    endpoint = f"/api/playground/traces/{trace_id}"
    for call in ("gdeclaw-4", "gdeclaw-5", "gdeclaw-6"):
        partial = client.get(endpoint, params={"span_id": call}).json()
        assert partial["selected_span"] == call
        assert partial["capture"]["mode"] == "partial"
        assert partial["capture"]["request_packet"]
        assert partial["parameters"] == {"messages": []}
        packet = client.get(endpoint + "/packet", params={
            "span_id": call, "direction": "request", "download": True,
        }).json()
        assert packet["messages"][0] == system


def test_zip_is_shared_by_sessions_and_removed_only_after_last_trace(tmp_path):
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": session}
        if number == 0 else event("trace.started", 1, {"input": [{"role": "user", "content": session}]})
        for session in ("one", "two") for number in (0, 1)
    ]
    raw = packed([("events.jsonl", b"\n".join(map(encode, records)))])
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    first, second = client.post("/api/import", files={"files": ("bundle.zip", raw)}).json()["trace_ids"]
    store = app.state.store
    with store.connect() as db:
        assert db.execute("SELECT content FROM gdeclaw_archives").fetchone()[0] == raw
        assert db.execute("SELECT COUNT(*) FROM gdeclaw_trace_archives").fetchone()[0] == 2
    assert "content_base64" not in store.trace(first)["data"]["gdeclaw"]["archive"]
    assert client.delete(f"/api/traces/{first}").status_code == 200
    assert client.get(f"/api/traces/{second}/gdeclaw?archive=true").content == raw
    assert client.delete(f"/api/traces/{second}").status_code == 200
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM gdeclaw_archives").fetchone()


@pytest.mark.parametrize("use_archive", [True, False], ids=["zip", "jsonl"])
@pytest.mark.asyncio
async def test_job_keeps_the_processed_input_for_evidence_review(tmp_path, archive, monkeypatch, use_archive):
    from tracelens.diagnosis import orchestrator
    from tracelens.workflows.queue import JobQueue

    raw, records, _ = archive
    if not use_archive:
        records[4]["data"]["response"]["output"][0]["text"] = "订单已送达"
    settings = Settings(data_dir=tmp_path, base_url="http://127.0.0.1", model="test-model")
    app = create_app(settings)
    client = TestClient(app)
    store = app.state.store
    if use_archive:
        trace_id, = client.post("/api/import", files={"files": ("bundle.zip", raw)},
                                data={"outcome": "failed"}).json()["trace_ids"]
    else:
        trace, = convert_gdeclaw(records, "events.jsonl")
        trace.outcome = "failed"
        trace_id = store.add_trace(trace)["id"]
    job = store.enqueue(trace_id, "live", config={"diagnosis_mode": "fast"})

    async def fake_diagnosis(trace, settings, progress):
        evidence = locate_quote("订单已送达", trace, preferred=4, exact_step=True)
        assert evidence["original_matched"]
        return {"schema_version": 2, "algorithm": "AgentDebugX", "evidence": [evidence],
                "attribution": {"critical_step": 4, "summary": "fixture"}, "usage": {"requests": 0}}

    monkeypatch.setattr(orchestrator, "diagnose_agentdebugx", fake_diagnosis)
    assert await JobQueue(store, settings).diagnose_job(job) == "completed"
    detail = client.get(f"/api/trace-library/{trace_id}/diagnosis", params={"job_id": job["id"]}).json()
    conclusion = detail["job"]["result"]
    evidence, = conclusion["evidence"]
    text = detail["trace"]["data"]["messages"][4]["content"]
    assert text[evidence["start"]:evidence["end"]] == "订单已送达"
    assert conclusion["input_projection"]["version"] == "gdeclaw-evidence-v7"
    assert "input_snapshot" not in conclusion
    stored_text = client.get(f"/api/traces/{trace_id}").json()["data"]["messages"][4]["content"]
    assert stored_text != text
    if use_archive:
        assert "订单已送达" not in stored_text
    else:
        assert "订单已送达" in stored_text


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


def test_snapshot_delta_keeps_edits_new_blocks_and_original_packets():
    from tracelens.trajectories.gdeclaw_preview import call_preview

    call = {"type": "tool_call", "id": "run", "name": "query", "input": {"created_at": "business-time"},
            "created_at": "recorder-time", "state": "pending"}
    output = {"type": "tool_result", "id": "run", "output": [
        {"type": "text", "id": "block-id", "text": "earlier payload", "created_at": "recorder-time"}]}
    blocks = [{**call, "state": "complete"}, output]
    tail = {"type": "text", "text": "Final decision"}

    def observed(seq, content, **kwargs):
        return event("message.observed", seq, {"message": {"role": "assistant", "content": content}}, **kwargs)

    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "snapshots"},
        event("trace.started", 1, {"goal": "test"}),
        event("model.call.completed", 2, {"response": {"content": [call], "finished_reason": "completed"}}),
        event("tool.error", 3, {"response": output, "state": "error", "runtime_state": "success"}),
        observed(4, blocks),
        observed(5, [*blocks, tail]),
        event("trace.completed", 6, {"messages": [{"message_event_id": "event-5"}]}),
        observed(7, [tail], trace="other"),
        observed(8, [tail], trace="other"),
        observed(9, [{"type": "text", "text": "Changed decision"}], trace="other"),
        event("context.compaction.completed", 10, {"changed": True}, trace="other"),
        observed(11, [{"type": "text", "text": "Changed decision"}], trace="other"),
    ]
    trace, = parse_upload(packed([("events.jsonl", b"\n".join(map(encode, rows)))]), "events.zip", workbench=True)
    projected, snapshot = project_failure_trace(trace)
    text = [m.content for m in projected.messages]
    assert len(text) == len(rows)
    assert "business-time" in text[2] and "recorder-time" not in "".join(text)
    assert "runtime_state\nsuccess" in text[3] and "recorded error" in text[3]
    assert "tool_call #2 complete" in text[4] and "tool_result #3" in text[4]
    assert "earlier payload" not in "".join(text[4:])
    assert "Final decision" in text[5] and "after #4" in text[5]
    assert "Final decision" in text[7] and "Final decision" not in text[8]
    assert all("Changed decision" in text[i] for i in (9, 11))
    assert locate_quote("Final decision", projected, preferred=5, exact_step=True)["field_path"] == "/data/message"
    assert len(snapshot["messages"]) == len(rows)
    assert archived_event_packet(trace.model_dump(), 5)["event"]["data"]["message"]["content"] == [*blocks, tail]
    preview = call_preview(trace.model_dump(), "gdeclaw-2")
    assert preview["sections"][-1] == {"step": 5, "label": "末次回复", "text": "Final decision", "truncated": False}


def test_archive_preview_is_scoped_and_bounded(tmp_path, archive):
    raw, _, _ = archive
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    trace_id, = client.post("/api/import", files={"files": ("data.zip", raw, "application/zip")}).json()["trace_ids"]
    path = f"/api/traces/{trace_id}/gdeclaw/calls"
    assert client.get(f"{path}/unknown/preview").status_code == 404
    preview = client.get(f"{path}/gdeclaw-2/preview").json()
    assert preview["sections"][-1]["text"] == "订单 42 已送达"
    assert preview["sections"][-1]["step"] == 5
    response = client.get(f"{path}/gdeclaw-4/preview")
    assert "订单已送达" in response.text
    assert "never-to-model" not in response.text and "unlinked-history" not in response.text


def test_gdeclaw_sampling_preserves_recovery_and_spans_the_session():
    from tracelens.diagnosis.engines.trace.evidence import lazy_tool_selection

    tools = [{"span_id": str(i), "title": "lookup", "has_input": True, "has_output": True,
              "start_offset_us": i, "end_offset_us": i + 1, "status_code": "error" if i == 75 else "ok",
              "finish_reason": None, "output": None} for i in range(100)]
    chosen = lazy_tool_selection(tools, {c["span_id"]: "root" for c in tools}, 32)
    assert len(chosen) == 32 and {"0", "75", "76", "99"} <= chosen.keys()
    assert any(40 <= int(i) <= 60 for i in chosen)


@pytest.mark.parametrize("variant", ["same", "different", "scope", "name", "partial", "duplicate", "reused"])
def test_gdeclaw_reuses_arguments_only_from_verified_full_requests(variant, monkeypatch):
    args = {"path": "long-source-" * 12, "version": 1}
    part = {"id": "one", "type": "tool_call", "input": args, "name": "read"}
    body = [part, part] if variant == "duplicate" else [part]
    tool = {"tool_name": "other" if variant == "name" else "read", "tool_call_id": "one",
            "input": {**args, "version": True} if variant == "different" else args}
    rows = [{"type": "session.header", "seq": 0, "root_session_id": "session"},
            event("model.call.completed", 1, {"response": {"content": body}}),
            event("tool.queued", 2, tool),
            event("tool.started", 3, {"tool_call_id": "one"}),
            event("tool.completed", 4, {"tool_call_id": "one", "response": "result"})]
    if variant == "scope":
        rows[1]["trace"] = "different-agent"
    if variant == "partial":
        monkeypatch.setattr("tracelens.trajectories.adapters.gdeclaw_input.ROW_BYTES", 100)
    if variant == "reused":
        rows.append(event("tool.queued", 5, tool))
    trace, = convert_gdeclaw(rows, "events.jsonl")
    projected, _ = project_failure_trace(trace)
    texts = [m.content for m in projected.messages]
    assert len(texts) == len(rows)
    assert ("args #1[0]" in texts[2]) == (variant in ("same", "reused"))
    if variant not in ("same", "reused"):
        assert "/data/input" in texts[2]
    else:
        assert "long-source" in texts[1] and "long-source" not in texts[2]
    assert "tool #2" in texts[3] and "result" in texts[4]
    if variant == "reused":
        assert "long-source" in texts[5] and "args #1" not in texts[5]


def test_gdeclaw_nested_model_output_keeps_finish_and_refusal_and_drops_exact_alias():
    response = {"choices": [{"message": {"role": "assistant", "content": "partial", "refusal": "declined"},
                             "finish_reason": "length"}], "usage": {"total_tokens": 100}}
    rows = [{"type": "session.header", "seq": 0, "root_session_id": "session"},
            event("model.call.completed", 1, {"response": response, "output": response, "result": "different"})]
    trace, = convert_gdeclaw(rows, "events.jsonl")
    projected, _ = project_failure_trace(trace)
    text = projected.messages[1].content
    assert text.count("declined") == 1 and "length" in text and "different" in text
    assert "total_tokens" not in text


def test_execution_mainline_uses_indexed_user_and_context_changes():
    from tracelens.trajectories.execution_view import workbench_execution

    rows = [
        {"type": "session.header", "seq": 0, "root_session_id": "sample", "root_agent_id": "helper"},
        event("trace.started", 1, {"input": [{"role": "user", "content": "First request"}]}),
        event("message.observed", 2, {"message": {"role": "user", "content": "Also verify"}}),
        event("message.observed", 3, {"message": {"role": "assistant", "content": "Ready"}}),
        event("context.compaction.skipped", 4, {"compaction_id": "a", "changed": False}),
        event("context.compaction.completed", 5, {"compaction_id": "b", "changed": True}),
        event("context.input_changed", 6, {"reason": "unknown", "before_count": 3, "after_count": 3}),
        event("context.input_changed", 7, {"before_count": 3, "after_count": 2}),
        event("trace.completed", 8, {"output": "Done"}),
    ]
    raw = packed([("events.jsonl", b"\n".join(map(encode, rows)))])
    trace, = parse_upload(raw, "sample.zip", workbench=True)
    data = trace.model_dump()
    for summary in (True, False):
        view = workbench_execution(data, summary=summary)
        markers = {c["span_id"]: c["milestone"] for c in view["calls"]}
        assert {s["step"]: markers[s["span_id"]] for s in view["message_sources"]
                if markers[s["span_id"]]} == {2: "user", 5: "compaction", 7: "context"}
    assert data == trace.model_dump()
