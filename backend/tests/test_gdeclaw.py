from copy import deepcopy
from io import BytesIO
import json
from time import monotonic, sleep
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi.testclient import TestClient

from tracelens.config import ROOT, Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.diagnosis.input import to_unified
from tracelens.main import create_app
from tracelens.trajectories.adapters.gdeclaw import convert_gdeclaw
from tracelens.trajectories.execution_view import execution_view
from tracelens.trajectories.adapters.gdeclaw_adapter import GDECLAW_ZIP_REQUIRED
from tracelens.trajectories.ingest import parse_upload

from test_chief import chief_answer
from test_trajdebug import provider  # noqa: F401


def event(kind, seq, data, **fields):
    return {"type": kind, "seq": seq, "time": "<epoch_ms>", "trace": "root",
            "id": "reused-id", "call": "model-1", "data": data, **fields}


@pytest.fixture
def records():
    blob = {"_trajectory_blob_ref": {"key": "opaque-ref", "size": 23}}
    return [
        {"type": "session.header", "seq": 0, "version": 7, "sequence_scope": "session",
         "root_session_id": "session-1", "root_agent_id": "order-agent", "chat_id": "local-chat"},
        event("trace.started", 1, {"input": [{"role": "user", "content": "查询订单"}]}, agent="order-agent"),
        event("tool.queued", 5, {"tool_call_id": "a", "tool_name": "lookup", "input": blob}),
        event("model.call.started", 2, {"model": "fixture-model", "messages": [blob],
                                       "headers": {"Authorization": "raw-only"}}),
        event("model.call.completed", 3, {"usage": {"input_tokens": 10, "cached_input_tokens": 4},
                                          "response": {"content": [{"type": "tool_use", "id": "a"}]}}),
        event("tool.started", 6, {"tool_call_id": "a", "tool_name": "lookup"}),
        event("tool.error", 7, {"tool_call_id": "a", "tool_name": "lookup", "duration_ms": 12.5,
                                "execution": {"exit_code": 1}, "response": {"output": blob}}),
        event("approval.requested", 8, {"request_id": "approval-1", "tool_call_id": "a"}),
        event("approval.resolved", 9, {"request_id": "approval-1", "tool_call_id": "a", "decision": "approved"}),
        event("tool.started", 10, {"tool_call_id": "b", "tool_name": "lookup", "input": {"order": 1}}),
        event("tool.completed", 11, {"tool_call_id": "b", "tool_name": "lookup",
                                     "response": {"output": {"found": True}}, "state": "completed"}),
        event("unknown.future.event", 12, {"unicode": "字段\u2028文本", "extra": [None, {"count": 4}]}),
        event("message.observed", 13, {"message": {"role": "assistant", "content": "订单已发出"}}),
        event("trace.completed", 15, {"status": "completed", "messages": [{"message_event_id": "reused-id"}]}),
    ]


def encode(records):
    return "\n".join(json.dumps(row, ensure_ascii=False) for row in records).encode()


def pack_events(content):
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("events.jsonl", content)
    return output.getvalue()


def test_event_order_provenance_and_failure_engine_inputs(records):
    [trace] = convert_gdeclaw(records, "gdeclaw.jsonl")
    assert trace.outcome == "unknown"
    assert trace.task_description == "查询订单"
    assert trace.agent_identity.name == "order-agent"
    assert trace.gdeclaw.records == records
    assert len(trace.gdeclaw.warnings) == 2
    assert len(trace.messages) == len(records)
    assert [json.loads(message.content)["seq"] for message in trace.messages] == sorted(r["seq"] for r in records)
    assert trace.messages[2].source_step == "gdeclaw:4"
    assert "raw-only" not in trace.messages[2].content
    assert "local-chat" not in trace.messages[0].content
    trace.outcome = "failed"

    view = execution_view(trace.model_dump())
    calls = {call["span_id"]: call for call in view["calls"]}
    links = {link["step"]: link["span_id"] for link in view["message_sources"] if link["primary"]}
    for message in trace.messages:
        number = int(message.source_step.split(":")[1])
        assert records[number - 1] in calls[links[message.step]]["raw"]["records"]
    first_tool, second_tool = (calls[links[step]] for step in (4, 9))
    assert first_tool["span_id"] != second_tool["span_id"]
    assert first_tool["parent_id"] == links[2]
    assert first_tool["duration_us"] == 12500 and first_tool["status_code"] == "error"
    assert calls[links[7]]["parent_id"] == first_tool["span_id"]
    assert calls[links[7]]["status_code"] == "approved"
    assert all(call["start_offset_us"] is None and call["end_offset_us"] is None for call in calls.values())

    chief = to_chief(trace)["history"]
    debugx = to_agentdebugx(trace)["events"]
    assert len(to_unified(trace)["messages"]) == len(chief) == len(debugx) == len(records)
    assert chief[2]["content"] == debugx[2]["output"] == trace.messages[2].content
    assert chief[6]["role"] == "order-agent" and chief[6]["parent_step"] == 2
    assert debugx[2]["event_type"] == "llm.call" and debugx[4]["event_type"] == "tool.call"
    assert debugx[6]["event_type"] == "error" and debugx[6]["parent_event_id"] == "step-2"


def test_trace_s_uses_captured_recovery_without_inventing_time(records):
    [trace] = convert_gdeclaw(records, "gdeclaw.jsonl")
    trace.outcome = "succeeded"
    evidence, refs, metrics = build_evidence(trace)
    assert evidence["efficiency_candidates"] == ["T2"]
    assert evidence["recovery_candidates"] == {"T1": ["T2", "delivery"]}
    assert evidence["final_delivery"]["text"] == "订单已发出"
    assert refs["T1"]["span_id"] != refs["T2"]["span_id"] and metrics["errors"] == 1


def test_completion_reference_keeps_delivery_after_cleanup_activity(records):
    records[-2]["id"] = "visible-answer"
    records[-1]["data"]["messages"] = [{"message_event_id": "visible-answer"}]
    records.insert(-1, event("tool.completed", 14, {
        "tool_call_id": "audit", "tool_name": "audit", "response": {"output": {"recorded": True}},
    }))
    [trace] = convert_gdeclaw(records, "gdeclaw.jsonl")
    evidence, refs, stats = build_evidence(trace)
    assert evidence["final_delivery"]["text"] == "订单已发出"
    assert stats["delivery"] == {"reason": "completion_reference", "evidence": refs["delivery"]}
    assert json.loads(trace.messages[refs["delivery"]["step"]].content)["type"] == "message.observed"


@pytest.mark.parametrize("variant,reason", [
    ("empty", "empty"), ("blob", "external_reference"), ("missing", "missing_reference"),
    ("duplicate", "ambiguous_reference"), ("late_tool", "later_tool"),
])
def test_delivery_declines_unverifiable_or_intermediate_candidates(records, variant, reason):
    answer, completion = records[-2:]
    answer["id"] = "visible-answer"
    completion["data"]["messages"] = [{"message_event_id": answer["id"]}]
    if variant == "empty":
        answer["data"]["message"]["content"] = "  "
    if variant == "blob":
        answer["data"]["message"]["content"] = {"_trajectory_blob_ref": {"key": "body"}}
    if variant == "missing":
        completion["data"]["messages"][0]["message_event_id"] = "unavailable-answer"
    if variant == "duplicate":
        other = deepcopy(answer)
        other["seq"] = 14
        records.insert(-1, other)
    if variant == "late_tool":
        records.insert(-1, event("tool.started", 14, {"tool_call_id": "late", "tool_name": "lookup"}))
        completion["data"]["messages"] = []
    [trace] = convert_gdeclaw(records, "gdeclaw.jsonl")
    evidence, refs, stats = build_evidence(trace)
    assert evidence["final_delivery"] is None and "delivery" not in refs
    assert stats["efficiency_coverage"]["delivery"] == "missing"
    assert stats["delivery"]["reason"] == reason and stats["delivery"]["evidence"]


def test_fallback_stays_with_the_newest_gdeclaw_turn(records):
    records.extend([
        event("message.observed", 16, {"message": {"role": "user", "content": "修改配送地址"}}, id="new-turn"),
        event("trace.completed", 17, {"messages": [{"message_event_id": "new-turn"}]}),
    ])
    [trace] = convert_gdeclaw(records, "gdeclaw.jsonl")
    evidence, _, stats = build_evidence(trace)
    assert evidence["final_delivery"] is None and stats["delivery"]["reason"] == "no_candidate"


def test_inline_root_result_can_supply_delivery_when_message_reference_is_missing(records):
    records[-1]["data"].update(messages=[{"message_event_id": "missing"}], structured_output={"done": True})
    [trace] = convert_gdeclaw(records, "gdeclaw.jsonl")
    evidence, refs, stats = build_evidence(trace)
    assert json.loads(evidence["final_delivery"]["text"]) == {"done": True}
    assert stats["delivery"]["reason"] == "agent_output"
    assert json.loads(trace.messages[refs["delivery"]["step"]].content)["type"] == "trace.completed"


def test_reused_call_id_preserves_each_invocation_and_its_children(records):
    first_model_call = records[3:5]
    second_model_call = [
        event("model.call.started", 8, {"model": "fixture-model", "messages": [{"content": "retry"}]}),
        event("model.call.completed", 9, {"response": {"content": "second response"}}),
    ]
    log = [*records[:3], *first_model_call, *records[5:7], *second_model_call, *records[9:]]
    [trace] = convert_gdeclaw(log, "gdeclaw.jsonl")
    calls = execution_view(trace.model_dump())["calls"]
    models = [call for call in calls if call["kind"] == "LLM"]
    tools = [call for call in calls if call["kind"] == "TOOL"]
    assert [model["raw"]["records"] for model in models] == [first_model_call, second_model_call]
    assert [tool["parent_id"] for tool in tools] == [model["span_id"] for model in models]


def test_gdeclaw_library_preview_and_original_reloads(tmp_path, records, deepagent_template):
    app = create_app(Settings(data_dir=tmp_path, base_url="http://127.0.0.1:9/v1", model="fixture"))
    client = TestClient(app)
    log = ("files", ("gdeclaw.zip", pack_events(encode(records)), "application/zip"))
    [trace_id] = client.post("/api/import", files=[log]).json()["trace_ids"]
    assert client.post("/api/import", files=[log]).json()["trace_ids"] == [trace_id]
    mutated_records = deepcopy(records)
    mutated_records[0]["chat_id"] = "another-local-chat"
    updated = ("files", ("gdeclaw.zip", pack_events(encode(mutated_records)), "application/zip"))
    [different_id] = client.post("/api/import", files=[updated]).json()["trace_ids"]
    assert different_id != trace_id
    rows = client.get("/api/trace-library", params={"input_format": "gdeclaw"}).json()["items"]
    assert {row["id"] for row in rows} == {trace_id, different_id}
    assert {row["agent_name"] for row in rows} == {"order-agent"}
    detail = client.get(f"/api/traces/{trace_id}").json()["data"]
    assert detail["gdeclaw"]["record_count"] == len(records) and "records" not in detail["gdeclaw"]
    assert detail["outcome"] == "unknown"

    template = (ROOT / "frontend/public/templates/gdeclaw-template.zip").read_bytes()
    [example] = parse_upload(template, "template.zip", workbench=True)
    model = next(call for call in execution_view(example.model_dump())["calls"] if call["kind"] == "LLM")
    assert (model["start_offset_us"], model["end_offset_us"], model["duration_us"]) == (100000, 350000, 250000)
    deepagent_template["outcome"] = "succeeded"
    otel = (ROOT / "examples/otel-genai.json").read_bytes()
    preview = client.post("/api/import/preview", files=[
        log, ("files", ("deepagent.json", json.dumps(deepagent_template))), ("files", ("otel.jsonl", otel)),
    ]).json()
    assert {row["input_format"] for row in preview["rows"]} == {"gdeclaw", "deepagent", "otel_genai"}
    task = client.post("/api/tasks", json={"name": "mixed formats", "preview_id": preview["id"],
                                           "unknown_outcome": "failed"})
    assert task.status_code == 200, task.text
    reloaded = TestClient(create_app(Settings(data_dir=tmp_path)))
    source = reloaded.get(f"/api/traces/{trace_id}/gdeclaw")
    assert "attachment" in source.headers["Content-Disposition"]
    assert [json.loads(line) for line in source.text.split("\n") if line] == records


def test_standalone_gdeclaw_uploads_and_old_uncommitted_previews_are_rejected(tmp_path, records):
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    raw = encode(records)
    with pytest.raises(ValueError, match="仅支持 ZIP 导入"):
        parse_upload(json.dumps(records).encode(), "events.json")
    files = {"files": ("gdeclaw.jsonl", raw, "application/x-ndjson")}
    imported = client.post("/api/import", files=files)
    assert imported.status_code == 422 and imported.json()["detail"] == GDECLAW_ZIP_REQUIRED
    preview = client.post("/api/import/preview", files=files).json()
    assert preview["rows"] == [] and preview["files"][0]["errors"] == [GDECLAW_ZIP_REQUIRED]

    trace, = convert_gdeclaw(records, "gdeclaw.jsonl")
    store = app.state.store
    old_preview = store.save_preview([{"id": "0", "errors": [], "traces": [trace.model_dump()]}])
    staged = client.post("/api/tasks", json={"name": "legacy preview", "preview_id": old_preview, "unknown_outcome": "failed"})
    assert staged.status_code == 422 and staged.json()["detail"] == GDECLAW_ZIP_REQUIRED
    trace.outcome = "failed"
    saved = store.add_trace(trace)
    reused = client.post("/api/tasks", json={"name": "historical trajectory", "trace_ids": [saved["id"]]})
    assert reused.status_code == 200


def test_ambiguous_and_malformed_records_are_rejected(records):
    duplicate = encode(records).replace(b'"duration_ms": 12.5', b'"duration_ms": 10, "duration_ms": 12.5')
    with pytest.raises(ValueError, match="重复字段名"):
        parse_upload(pack_events(duplicate), "gdeclaw.zip", workbench=True)
    records[-1]["seq"] = "unknown"
    with pytest.raises(ValueError, match="非负整数 seq"):
        parse_upload(pack_events(encode(records)), "gdeclaw.zip", workbench=True)


def test_gdeclaw_task_runs_failure_engines_and_exports_source(tmp_path, provider):
    endpoint, calls, state = provider
    state.update(critical_step=1, extra_request_reply=chief_answer)
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "refund-1", "root_agent_id": "agent"},
        event("tool.queued", 1, {"tool_call_id": "refund", "tool_name": "issue_refund", "input": "issue_refund()"}),
        event("tool.error", 2, {"tool_call_id": "refund", "response": {"output": "Missing approval"}}),
        event("trace.completed", 3, {"status": "completed"}),
    ]
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", api_key="", timeout=5, max_retries=0)
    archive = pack_events(encode(records))
    with TestClient(create_app(settings)) as client:
        [trace_id] = client.post("/api/import", files={"files": ("gdeclaw.zip", archive)},
                                 data={"outcome": "failed"}).json()["trace_ids"]
        task = client.post("/api/tasks", json={"name": "GDEClaw diagnosis", "trace_ids": [trace_id],
                                               "start": True, "prompt_language": "en", "diagnosis_mode": "deep"})
        assert task.status_code == 200, task.text
        task_id, run_id = (task.json()[key] for key in ("task_id", "run_id"))
        path = f"/api/tasks/{task_id}/runs/{run_id}/traces/{trace_id}"
        deadline = monotonic() + 15
        while True:
            job = client.get(path).json()["job"]
            if job["status"] in ("completed", "failed") or monotonic() > deadline:
                break
            sleep(0.05)
        assert job["status"] == "completed", job
        assert {engine: run["status"] for engine, run in job["result"]["engine_runs"].items()} == {
            "trajdebug": "completed", "agentdebugx": "completed", "chief": "completed",
        }
        assert {call["stage"] for call in calls} >= {"agentdebugx", "detection"}
        report = client.get(f"/api/jobs/{job['id']}/export?format=json").json()
        assert report["trace"]["data"]["gdeclaw"]["archive"]["event_path"] == "events.jsonl"
        assert client.get(f"/api/traces/{trace_id}/gdeclaw", params={"archive": True}).content == archive
