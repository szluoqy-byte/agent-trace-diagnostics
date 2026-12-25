import json
from copy import deepcopy
from gzip import compress
from pathlib import Path

from fastapi.testclient import TestClient

from test_deepagent import completion, export, span
from test_gdeclaw_archive import encode, event, packed
from test_otel_genai import set_attribute, spans
from tracelens.config import Settings
from tracelens.main import create_app
from tracelens.trajectories.protocols.otlp import INPUT, OUTPUT, read_attributes, structured_value
from tracelens.trajectories.conversation_view import conversation_view
from tracelens.trajectories.ingest import parse_upload


def user(text):
    return {"role": "user", "content": text}


def reply(text):
    return {"role": "assistant", "content": text}


def test_deepagent_growing_history_and_same_text_follow_up():
    question = user("再查一次")
    first = completion("第一次回复", "stop")
    draft = export([
        span("root", "AGENT", 0, 10, request={"message": question["content"]},
             response={"parts": [{"type": "text", "text": "报告已生成。"},
                                {"type": "output_file", "name": "报告.pptx", "path": "/out/report.pptx"}]}),
        span("model-1", "LLM", 1, 2, parent="root", request={"messages": [question]}, response=first),
        span("model-retry", "LLM", 3, 4, parent="root", request={"messages": [question]}, response=first),
        span("model-2", "LLM", 5, 7, parent="root", request={"messages": [
            question, first["choices"][0]["message"], question,
        ]}, response=completion("模型回复", "stop")),
    ])
    trace, = parse_upload(encode(draft), "deepagent.json", workbench=True)
    second, initial = conversation_view(trace.model_dump())["turns"]
    assert [initial["number"], second["number"]] == [1, 2]
    assert initial["input"]["text"] == second["input"]["text"] == question["content"]
    assert initial["output"]["text"] == "第一次回复"
    assert initial["output"]["origin"] == "model"
    assert second["output"]["origin"] == "agent"
    assert second["input"]["source"]["span_id"] == "model-2"
    assert second["output"]["source"]["span_id"] == "root"
    assert "报告已生成。" in second["output"]["text"]
    assert "报告.pptx" in second["output"]["text"]


def test_deepagent_later_independent_run_has_no_prior_reply():
    value = export([
        span("root-1", "AGENT", 0, 4, request={"message": "first"}, response="已交付"),
        span("root-2", "AGENT", 5, 9, request={"message": "second"}),
        span("query", "LLM", 6, 7, parent="root-2", request={"messages": [user("second")]},
             response=completion(None, "tool_calls", tool_calls=[{"id": "calling"}])),
    ])
    trace, = parse_upload(encode(value), "deepagent.json")
    second, initial = conversation_view(trace.model_dump())["turns"]
    assert initial["output"]["text"] == "已交付"
    assert second["output"]["text"] == ""
    assert second["output"]["status"] == "incomplete"


def test_gdeclaw_reused_run_id_and_block_reference_with_latest_unanswered_turn(tmp_path):
    block = "message-block-" + "b" * 64 + ".json.gz"
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "test"},
        event("trace.started", 1, {"input": [user("first")]}),
        event("message.observed", 2, {"message": user("first")}),
        event("message.observed", 3, {"message": {"role": "assistant", "content": [
            {"type": "text", "text": "内部进度"},
            {"type": "tool_call", "name": "check"},
            {"_trajectory_block_ref": block},
        ]}}),
        event("trace.completed", 4, {"messages": [{"message_event_id": "event-3"}]}),
        event("message.observed", 5, {"message": user("second")}),
        event("trace.started", 6, {"input": [user("first"), reply("已完成"), user("second")]}),
        event("model.call.started", 7, {}, call="unfinished"),
        event("message.observed", 8, {"message": reply("子 Agent 报文")}, trace="child", parent_trace="agent-run"),
        event("trace.completed", 9, {"messages": [{"message_event_id": "event-3"}]}),
    ]
    archive = packed([("run/events.jsonl", b"\n".join(map(encode, records))),
                      ("run/_blobs/" + block, compress(encode({"type": "text", "text": "已完成"})))])
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    imported = client.post("/api/import", files={"files": ("run.zip", archive)})
    assert imported.status_code == 200
    trace_id = imported.json()["trace_ids"][0]
    response = client.get(f"/api/traces/{trace_id}/conversation")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    second, initial = data["turns"]
    assert initial["input"]["text"] == "first"
    assert initial["output"]["text"] == "已完成"
    assert initial["output"]["source"]["step"] == 3
    assert second["input"]["source"]["step"] == 5
    assert second["input"]["text"] == "second"
    assert second["output"]["status"] == "missing"
    assert not second["output"]["text"]


def test_otel_serial_tool_call_and_new_user_remain_separate():
    envelope = json.loads((Path(__file__).parents[2] / "examples/otel-genai.json").read_text())
    last = spans(envelope)[-1]
    attrs = read_attributes(last["attributes"])
    new_call = deepcopy(last)
    new_call["spanId"] = "5555555555555555"
    new_call["startTimeUnixNano"] = str(int(last["endTimeUnixNano"]) + 1000)
    new_call["endTimeUnixNano"] = str(int(new_call["startTimeUnixNano"]) + 1000)
    set_attribute(new_call, INPUT, [*structured_value(attrs[INPUT], INPUT), *structured_value(attrs[OUTPUT], OUTPUT), user("follow-up")])
    set_attribute(new_call, OUTPUT, [])
    spans(envelope).append(new_call)
    trace, = parse_upload(encode(envelope), "fixture.json")
    latest, first = conversation_view(trace.model_dump())["turns"]
    assert trace.task_description == first["input"]["text"]
    assert first["output"]["origin"] == "model"
    assert first["output"]["source"]["step"] == 3
    assert latest["input"]["text"] == "follow-up"
    assert latest["input"]["source"]["step"] == 4
    assert latest["output"] is None
