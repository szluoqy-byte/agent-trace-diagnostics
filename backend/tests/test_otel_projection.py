"""OTLP exports with a short outer request and a preloaded model conversation."""
from copy import deepcopy
import json

import pytest
from fastapi.testclient import TestClient

from test_otel_genai import parsed, set_attribute, spans
from tracelens.api.playground import trace_request
from tracelens.config import Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.diagnosis.engines.trajdebug.input import to_unified
from tracelens.main import create_app
from tracelens.trajectories.adapters.otel_genai import INPUT, OPERATION, OUTPUT
from tracelens.trajectories.conversation_view import conversation_view
from tracelens.trajectories.registry import prepare_failure_trace


def message(role, text):
    return {"role": role, "parts": [{"type": "text", "content": text}]}


def span(number, operation=None):
    return {"traceId": "a" * 32, "spanId": str(number) * 16, "name": f"span {number}",
            "startTimeUnixNano": str(number * 1000), "endTimeUnixNano": str(10000 - number * 1000),
            "attributes": [{"key": OPERATION, "value": {"stringValue": operation}}] if operation else []}


@pytest.fixture
def capture():
    outer, marker, step, model = span(1), span(2, "invoke_agent"), span(3), span(4, "chat")
    request = message("user", "current")
    history = [message("system", "rules"), message("user", "earlier"), message("assistant", "reply")]
    set_attribute(outer, INPUT, [request])
    set_attribute(model, INPUT, [*history, request])
    for call in (outer, model):
        set_attribute(call, OUTPUT, [message("user", "reply")])
    return {"resourceSpans": [{"scopeSpans": [{"spans": [outer, marker, step, model]}]}]}


def test_confirmed_reply_import_views_and_engine_inputs(tmp_path, capture):
    outer, _, _, model = spans(capture)
    content = json.dumps([capture]).encode()
    files = [("files", ("trace.json", content, "application/json"))]
    client = TestClient(create_app(Settings(data_dir=tmp_path, base_url="", model="")))
    preview = client.post("/api/import/preview", files=files)
    assert preview.status_code == 200 and preview.json()["rows"][0]["steps"] == 5
    response = client.post("/api/import", files=files)
    assert response.status_code == 200
    trace_id, = response.json()["trace_ids"]
    data = client.get(f"/api/traces/{trace_id}").json()["data"]
    assert not data.get("linear_error")
    assert [item["span"] for item in data["otel"]["spans"]] == spans(capture)
    warnings = " ".join(data["otel"]["warnings"])
    assert all(key in warnings for key in ("user", "assistant", "parentSpanId", OPERATION, "gen_ai.provider.name"))
    assert [m["role"] for m in data["messages"]] == ["system", "user", "assistant", "user", "assistant"]
    assert [m["step"] for m in data["messages"] if m["judgable"]] == [4]
    for item, indexes in zip(data["messages"][-2:], ((3, 0), (0, 0))):
        assert [ref["span_id"] for ref in item["source_refs"]] == [model["spanId"], outer["spanId"]]
        assert [ref["message_index"] for ref in item["source_refs"]] == list(indexes)
    turn, = conversation_view(data)["turns"]
    assert turn["input"]["text"] == "current" and turn["output"]["text"] == "reply"
    assert turn["output"]["source"] == {"span_id": model["spanId"], "step": 4}
    replay = trace_request({"data": data, "title": "trace"}, None)
    assert len(replay["calls"]) == 1 and replay["selected_span"] == model["spanId"]
    assert len(replay["parameters"]["messages"]) == 4
    assert json.loads(replay["original_output"]["body"]) == [message("user", "reply")]

    trace = parsed(capture)
    trace.outcome = "failed"
    traj, agent, chief = to_unified(trace), to_agentdebugx(trace), to_chief(trace)
    assert traj["metadata"]["task_description"] == agent["goal"] == chief["question"] == "current"
    assert len(traj["messages"]) == len(agent["events"]) == len(chief["history"]) == 5
    assert agent["events"][-1]["metadata"]["source_refs"] == data["messages"][-1]["source_refs"]
    trace.outcome = "succeeded"
    evidence, refs, stats = build_evidence(trace)
    assert evidence["final_delivery"]["text"] == "reply"
    assert refs["delivery"]["step"] == 4 and refs["delivery"]["span_id"] == model["spanId"]
    assert stats["tools"] == 0


@pytest.mark.parametrize("reason", ["two_models", "different_request", "different_reply", "echo",
                                    "same_start", "third_call", "recorded_parent", "tool_result", "different_scope"])
def test_overlap_is_not_sufficient_to_merge_calls(capture, reason):
    outer, _, _, model = spans(capture)
    if reason == "two_models":
        outer["attributes"].extend(span(1, "chat")["attributes"])
    elif reason == "different_request":
        set_attribute(outer, INPUT, [message("user", "earlier")])
    elif reason == "different_reply":
        set_attribute(outer, OUTPUT, [message("user", "other")])
    elif reason == "same_start":
        outer["startTimeUnixNano"] = model["startTimeUnixNano"]
    elif reason == "third_call":
        third = deepcopy(model)
        third.update(spanId="5" * 16, startTimeUnixNano="7000", endTimeUnixNano="8000")
        spans(capture).append(third)
    elif reason == "recorded_parent":
        model["parentSpanId"] = "b" * 16
    elif reason == "different_scope":
        capture["resourceSpans"][0]["scopeSpans"].append({"scope": {"name": "other"}, "spans": [spans(capture).pop()]})
    else:
        output = message("user", "current") if reason == "echo" else {
            "role": "user", "parts": [{"type": "tool_call_response", "response": "result"}]}
        for call in (outer, model):
            set_attribute(call, OUTPUT, [output])
    trace = parsed(capture)
    assert "并发" in trace.linear_error and all(not m.judgable for m in trace.messages)
    assert build_evidence(trace)[0]["final_delivery"] is None


@pytest.mark.parametrize("role", ["user", "tool", "system"])
def test_unconfirmed_output_is_inspectable_but_cannot_be_attributed(capture, role):
    model = spans(capture)[-1]
    spans(capture)[:] = [model]
    set_attribute(model, OUTPUT, [message(role, "ambiguous")])
    trace = parsed(capture)
    assert role in trace.linear_error and trace.otel.spans[0]["span"] == model
    assert not any(m.judgable for m in trace.messages)
    assert build_evidence(trace)[0]["final_delivery"] is None
    trace.outcome = "failed"
    with pytest.raises(ValueError, match="输出角色"):
        prepare_failure_trace(trace)


def test_explicit_parent_and_model_failure_still_control_delivery(capture):
    chain = spans(capture)
    for parent, child in zip(chain, chain[1:]):
        child["parentSpanId"] = parent["spanId"]
    trace = parsed(capture)
    assert not trace.linear_error and build_evidence(trace)[0]["final_delivery"]["text"] == "reply"
    chain[-1]["status"] = {"code": 2}
    assert build_evidence(parsed(capture))[0]["final_delivery"] is None


@pytest.mark.parametrize("failure", ["outer_error", "marker_error", "model_length", "model_filter"])
def test_corroboration_does_not_override_failure_or_incomplete_output(capture, failure):
    outer, marker, _, model = spans(capture)
    if failure == "outer_error":
        outer["status"] = {"code": 2}
    elif failure == "marker_error":
        marker["status"] = {"code": "STATUS_CODE_ERROR"}
    else:
        reason = "length" if failure == "model_length" else "content_filter"
        set_attribute(model, "gen_ai.response.finish_reasons", [reason])
    trace = parsed(capture)
    assert build_evidence(trace)[0]["final_delivery"] is None
    if failure.startswith("model_"):
        assert not trace.linear_error and reason in trace.messages[-1].content
        assert conversation_view(trace.model_dump())["turns"][0]["output"]["status"] == "incomplete"


def test_missing_role_cannot_turn_a_tool_result_into_a_reply(capture):
    model = spans(capture)[-1]
    spans(capture)[:] = [model]
    set_attribute(model, OUTPUT, [{"parts": [{"type": "tool_call_response", "response": "x"}]}])
    trace = parsed(capture)
    assert trace.linear_error and build_evidence(trace)[0]["final_delivery"] is None


def test_missing_output_role_and_legacy_projection_refresh(capture):
    model = spans(capture)[-1]
    spans(capture)[:] = [model]
    set_attribute(model, OUTPUT, [{"parts": [{"type": "text", "content": "reply"}]}])
    trace = parsed(capture)
    assert not trace.linear_error and trace.messages[-1].role == "assistant"
    assert any("缺少 role" in warning for warning in trace.otel.warnings)
    trace.otel.adapter_version = "otel-evidence-v2"
    trace.task_description = "earlier"
    trace.messages[2].judgable = True
    refreshed, snapshot = prepare_failure_trace(trace)
    assert trace.task_description == "earlier" and trace.messages[2].judgable
    assert refreshed.task_description == "current" and not refreshed.messages[2].judgable
    assert snapshot["version"] == "otel-evidence-v3"
