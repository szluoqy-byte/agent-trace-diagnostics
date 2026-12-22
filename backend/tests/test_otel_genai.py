import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tracelens.config import Settings
from tracelens.evaluation.demo import demo_report
from tracelens.main import create_app
from tracelens.trajectories.models import Trajectory
from tracelens.trajectories.ingest import fingerprint, parse_upload
from tracelens.diagnosis.input import to_unified
from tracelens.diagnosis.engines.trajdebug.report import verify_upstream


@pytest.fixture
def envelope():
    return json.loads((Path(__file__).parents[2] / "examples/otel-genai.json").read_text())


def spans(envelope):
    return envelope["resourceSpans"][0]["scopeSpans"][0]["spans"]


def attribute(span, key):
    return next(item for item in span["attributes"] if item["key"] == key)


def set_attribute(span, key, value):
    target = next((item for item in span["attributes"] if item["key"] == key), None)
    if target is None:
        target = {"key": key}
        span["attributes"].append(target)
    target["value"] = {"stringValue": json.dumps(value)}


def parsed(envelope):
    return parse_upload(json.dumps(envelope).encode(), "fixture.json")[0]


def test_structured_anyvalue_history_sources_and_official_contract(envelope):
    trace = parsed(envelope)
    assert trace.dataset == "otel_genai" and trace.outcome == "unknown"
    assert not trace.linear_error and trace.otel.adapter_version == "otel-evidence-v2"
    assert [m.role for m in trace.messages] == ["user", "assistant", "tool", "assistant"]
    assert [m.step for m in trace.messages] == [0, 1, 2, 3]
    assert len(trace.messages[0].source_refs) == 2
    assert trace.messages[1].name == "refund-assistant"
    assert len(trace.messages[2].source_refs) == 2
    assert trace.messages[2].source_refs[-1].attribute == "gen_ai.tool.call.result"
    assert trace.messages[2].judgable is False
    assert trace.otel.spans[0]["span"] == spans(envelope)[0]
    trace.outcome = "failed"
    unified = to_unified(trace)  # Executes the unmodified official validator.
    assert unified["metadata"]["reward"] == 0
    assert unified["metadata"]["annotation"] == {}
    assert all("source_refs" not in m and "source_step" not in m for m in unified["messages"])
    assert trace.task_id not in json.dumps(unified["messages"])
    verify_upstream()


def test_json_string_messages_repeated_text_and_original_content(envelope):
    call = spans(envelope)[0]
    identical = {"role": "user", "parts": [{"type": "text", "content": "repeat"}]}
    set_attribute(call, "gen_ai.input.messages", [identical, identical])
    set_attribute(call, "gen_ai.output.messages", [{"role": "assistant", "content": "repeat"}])
    spans(envelope)[:] = [call]
    trace = parsed(envelope)
    assert [m.content for m in trace.messages] == ["repeat", "repeat", "repeat"]


def test_jsonl_groups_shuffled_batches_multiple_traces_and_duplicate_exports(envelope):
    first, second = copy.deepcopy(envelope), copy.deepcopy(envelope)
    spans(first)[:] = [spans(envelope)[2]]
    spans(second)[:] = spans(envelope)[:2]
    other = copy.deepcopy(envelope)
    for span in spans(other):
        span["traceId"] = "a" * 32
    content = "\n".join(json.dumps(v) for v in (first, second, second, other))
    traces = parse_upload(content.encode(), "spans.jsonl")
    assert len(traces) == 2
    assert all(len(t.messages) == 4 and len(t.otel.spans) == 3 for t in traces)


def test_no_unobserved_tool_result_or_transport_status_promoted_to_input(envelope):
    spans(envelope)[0]["status"] = {"code": 2, "message": "RAW_TELEMETRY_SECRET"}
    spans(envelope)[:] = spans(envelope)[:2]
    trace = parsed(envelope)
    assert len(trace.messages) == 2 and trace.outcome == "unknown"
    trace.outcome = "failed"
    serialized = json.dumps(to_unified(trace))
    assert '"status":"refunded"' not in serialized
    assert "RAW_TELEMETRY_SECRET" not in serialized
    assert "RAW_TELEMETRY_SECRET" in trace.model_dump_json()


def test_system_instruction_and_tool_schema_visibility(envelope):
    call = spans(envelope)[0]
    spans(envelope)[:] = [call]
    set_attribute(call, "gen_ai.system_instructions", [{"type": "text", "content": "visible policy"}])
    set_attribute(call, "gen_ai.tool.definitions", [{"name": "issue_refund", "description": "Requires approval"}])
    trace = parsed(envelope)
    assert trace.messages[0].role == "system" and trace.messages[0].content == "visible policy"
    assert trace.messages[0].source_refs[0].attribute == "gen_ai.system_instructions"
    trace.outcome = "failed"
    unified = to_unified(trace)
    assert "Requires approval" not in unified["metadata"]["task_description"]
    assert "Requires approval" not in unified["messages"][1]["content"]
    assert "Requires approval" in unified["messages"][2]["content"]


def test_same_system_instruction_in_both_fields_is_not_duplicated(envelope):
    call = spans(envelope)[0]
    spans(envelope)[:] = [call]
    set_attribute(call, "gen_ai.system_instructions", [{"type": "text", "content": "policy"}])
    set_attribute(call, "gen_ai.input.messages", [{"role": "system", "parts": [{"type": "text", "content": "policy"}]}, {"role": "user", "content": "task"}])
    trace = parsed(envelope)
    assert len(trace.messages) == 3
    assert len(trace.messages[0].source_refs) == 2


def test_agent_wrapper_is_kept_as_source_without_duplicating_leaf_calls(envelope):
    wrapper = copy.deepcopy(spans(envelope)[0])
    wrapper["spanId"] = "f" * 16
    wrapper["startTimeUnixNano"] = str(int(wrapper["startTimeUnixNano"]) - 100)
    wrapper["endTimeUnixNano"] = str(int(spans(envelope)[-1]["endTimeUnixNano"]) + 100)
    attribute(wrapper, "gen_ai.operation.name")["value"] = {"stringValue": "invoke_agent"}
    for span in spans(envelope):
        span["parentSpanId"] = wrapper["spanId"]
    spans(envelope).append(wrapper)
    trace = parsed(envelope)
    assert len(trace.messages) == 4 and len(trace.otel.spans) == 4
    assert any("外层" in warning for warning in trace.otel.warnings)


def test_missing_output_is_not_fabricated(envelope):
    call = spans(envelope)[0]
    spans(envelope)[:] = [call]
    call["attributes"] = [a for a in call["attributes"] if a["key"] != "gen_ai.output.messages"]
    trace = parsed(envelope)
    assert len(trace.messages) == 1 and trace.messages[0].role == "user"
    assert any("未采集输出" in warning for warning in trace.otel.warnings)


def test_ambiguous_tool_sources_are_not_presented_as_definite_evidence(envelope):
    duplicate = copy.deepcopy(spans(envelope)[1])
    duplicate["spanId"] = "d" * 16
    spans(envelope).append(duplicate)
    trace = parsed(envelope)
    assert len(trace.messages[2].source_refs) == 1
    assert any("匹配多个工具 span" in warning for warning in trace.otel.warnings)


def test_existing_message_format_keeps_priority_over_telemetry_attachment():
    raw = {"messages": [{"role": "user", "content": "existing task"}], "resourceSpans": []}
    trace = parse_upload(json.dumps(raw).encode(), "messages.json")[0]
    assert trace.messages[0].content == "existing task" and trace.otel is None


def make_nonlinear(envelope, problem):
    first, tool, last = spans(envelope)
    if problem == "parallel":
        last["startTimeUnixNano"] = first["startTimeUnixNano"]
    elif problem == "history":
        set_attribute(last, "gen_ai.input.messages", [{"role": "user", "content": "a different session"}])
    elif problem == "truncated":
        set_attribute(last, "gen_ai.input.messages", [{"role": "tool", "content": "short history"}])
    elif problem == "choices":
        set_attribute(first, "gen_ai.output.messages", [{"role": "assistant", "content": "a"},
                                                        {"role": "assistant", "content": "b"}])
    elif problem == "missing":
        for span in spans(envelope):
            span["attributes"] = [{"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}}]
    elif problem == "tool_only":
        spans(envelope)[:] = [tool]
    elif problem == "output_only":
        first["attributes"] = [a for a in first["attributes"] if a["key"] != "gen_ai.input.messages"]
    elif problem == "empty":
        set_attribute(first, "gen_ai.input.messages", [])
    elif problem == "blank":
        set_attribute(first, "gen_ai.input.messages", [{"role": "user", "content": "  "}])
    else:
        raise AssertionError(problem)


@pytest.mark.parametrize("problem,match", [
    ("parallel", "并发"), ("history", "历史"), ("truncated", "历史"), ("choices", "多个输出候选"),
    ("missing", "未采集消息内容"), ("tool_only", "未采集消息内容"), ("output_only", "缺少输入"),
    ("empty", "输入消息为空"), ("blank", "输入消息为空"),
])
def test_valid_observations_preserve_spans_without_inventing_a_linear_history(envelope, problem, match):
    from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
    from tracelens.diagnosis.engines.chief.runner import to_chief
    from tracelens.diagnosis.engines.trace.evidence import build_evidence

    make_nonlinear(envelope, problem)
    trace = parsed(envelope)
    assert trace.outcome == "unknown" and match in trace.linear_error
    assert trace.otel.adapter_version == "otel-observed-v1" and trace.linear_error in trace.otel.warnings
    assert trace.runtime_inputs == [] and not trace.agent_framework_description
    expected = {s["spanId"]: s for s in spans(envelope)}
    assert {row["span"]["spanId"]: row["span"] for row in trace.otel.spans} == expected
    assert all(m.role == "system" and not m.judgable for m in trace.messages)
    assert {m.source_refs[0].span_id for m in trace.messages} == expected.keys()
    if problem in {"history", "truncated", "missing", "tool_only", "output_only", "empty", "blank"}:
        assert trace.task_description == ""
    else:
        assert "order 42" in trace.task_description
    trace.outcome = "failed"
    for project in (to_unified, to_agentdebugx, to_chief):
        with pytest.raises(ValueError, match=match):
            project(trace)
    trace.outcome = "succeeded"
    evidence, _, stats = build_evidence(trace)
    assert evidence["final_delivery"] is None and not stats["complete_context"]
    assert "调用索引" not in json.dumps(evidence, ensure_ascii=False)
    assert stats["tools"] == (0 if problem == "missing" else 1)


@pytest.mark.parametrize("problem,match", [
    ("media", "暂不支持消息部分"), ("id", "traceId"), ("time", "结束时间"),
    ("parent", "parentSpanId"), ("cycle", "循环"), ("conflict", "冲突"),
    ("malformed", "AnyValue"), ("role", "role"), ("bad_json", "有效的 JSON"),
    ("wrong_output_role", "必须是 assistant"), ("operation", "operation.name"), ("non_genai", "GenAI trace"),
    ("span_name", "span.name"), ("kind", "span.kind"), ("status", "span.status"),
])
def test_malformed_telemetry_is_rejected_even_if_the_calls_are_concurrent(envelope, problem, match):
    make_nonlinear(envelope, "parallel")
    first, _, last = spans(envelope)
    if problem == "media":
        set_attribute(first, "gen_ai.input.messages", [{"role": "user", "parts": [{"type": "image", "url": "x"}]}])
    elif problem == "id":
        first["traceId"] = "invalid"
    elif problem == "time":
        first["endTimeUnixNano"] = "1"
    elif problem == "parent":
        first["parentSpanId"] = 9
    elif problem == "cycle":
        make_nonlinear(envelope, "missing")
        first["parentSpanId"] = last["spanId"]
        last["parentSpanId"] = first["spanId"]
    elif problem == "conflict":
        other = copy.deepcopy(first)
        other["name"] = "different"
        spans(envelope).append(other)
    elif problem == "malformed":
        attribute(first, "gen_ai.input.messages")["value"] = {"stringValue": "x", "intValue": "1"}
    elif problem == "role":
        set_attribute(first, "gen_ai.input.messages", [{"role": "invalid", "content": "x"}])
    elif problem == "bad_json":
        attribute(first, "gen_ai.input.messages")["value"] = {"stringValue": "not-json"}
    elif problem == "wrong_output_role":
        set_attribute(last, "gen_ai.output.messages", [{"role": "user", "content": "not an answer"}])
    elif problem == "operation":
        attribute(first, "gen_ai.operation.name")["value"] = {"intValue": "3"}
    elif problem == "non_genai":
        for span in spans(envelope):
            span["attributes"] = [{"key": "http.response.status_code", "value": {"intValue": "200"}}]
    elif problem == "span_name":
        first["name"] = []
    elif problem == "kind":
        first["kind"] = {}
    elif problem == "status":
        first["status"] = {"code": False}
    with pytest.raises(ValueError, match=match):
        parsed(envelope)


def test_mixed_frontend_upload_is_atomic_idempotent_and_persists_sources(tmp_path, envelope, deepagent_template):
    app = create_app(Settings(data_dir=tmp_path, base_url="http://127.0.0.1:9/v1", model="fixture"))
    # No lifespan: validate queue submission without making model calls.
    client = TestClient(app)
    deepagent_template["outcome"] = "succeeded"
    files = [("files", ("otel.json", json.dumps(envelope), "application/json")),
             ("files", ("deepagent.json", json.dumps(deepagent_template), "application/json"))]
    raw_messages = "\n".join(json.dumps({"role": role, "content": role}) for role in ("user", "assistant"))
    rejected = client.post("/api/import", files=[*files, ("files", ("messages.jsonl", raw_messages))])
    assert rejected.status_code == 422
    detail = rejected.json()["detail"]
    assert detail.startswith("工作台仅支持") and "DeepAgent" in detail and "OTel GenAI" in detail
    assert client.get("/api/traces").json() == []
    response = client.post("/api/import", files=files, data={"outcome": "failed"})
    assert response.status_code == 200, response.text
    ids = response.json()["trace_ids"]
    assert len(ids) == 2
    assert client.post("/api/import", files=files, data={"outcome": "failed"}).json()["trace_ids"] == ids
    trace = client.get("/api/traces/" + ids[0]).json()["data"]
    assert trace["outcome"] == "failed" and trace["otel"]["spans"]
    assert client.get("/api/traces/" + ids[1]).json()["data"]["outcome"] == "succeeded"
    assert client.get(f"/api/traces/{ids[0]}/otel").json()["spans"][0]["span"] == spans(envelope)[0]
    assert client.get(f"/api/traces/{ids[1]}/otel").status_code == 404
    otel_calls = client.get(f"/api/traces/{ids[0]}/execution").json()
    assert [call["span_id"] for call in otel_calls["calls"]] == [span["spanId"] for span in spans(envelope)]
    assert [call["duration_us"] for call in otel_calls["calls"]] == [
        (int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1000 for span in spans(envelope)
    ]
    assert [ref["span_id"] for ref in otel_calls["message_sources"] if ref["step"] == 2 and ref["primary"]] == [spans(envelope)[1]["spanId"]]
    deepagent_calls = client.get(f"/api/traces/{ids[1]}/execution").json()
    assert [call["span_id"] for call in deepagent_calls["calls"]] == ["agent", "model"]
    assert deepagent_calls["calls"][1]["depth"] == 1
    assert [(ref["step"], ref["span_id"]) for ref in deepagent_calls["message_sources"]] == [(0, "model"), (1, "agent")]
    queued = client.post("/api/jobs", json={"trace_ids": ids, "mode": "live"})
    assert queued.status_code == 200
    job_id = queued.json()["jobs"][0]["id"]
    app.state.store.update(job_id, status="completed", progress=100, result=demo_report())
    library = client.get('/api/trace-library?input_format=otel_genai&diagnosis=completed').json()
    assert [row['id'] for row in library['items']] == [ids[0]]
    assert library['items'][0]['input_format'] == 'otel_genai'
    history = client.get(f'/api/trace-library/{ids[0]}/history').json()
    assert history['diagnoses'][0]['job_id'] == job_id and history['diagnoses'][0]['run_id'] is None
    exported = client.get(f"/api/jobs/{job_id}/export?format=json").json()
    assert exported["trace"]["data"]["otel"] == trace["otel"]
    markdown = client.get(f"/api/jobs/{job_id}/export?format=md").text
    assert "OTel GenAI 来源" in markdown and trace["otel"]["trace_id"] in markdown
    reloaded = TestClient(create_app(Settings(data_dir=tmp_path)))
    bundle = reloaded.get(f"/api/traces/{ids[0]}/otel").json()
    assert bundle["spans"] == trace["otel"]["spans"]
    assert bundle["message_sources"][0]["source_refs"] == trace["messages"][0]["source_refs"]
    modified = copy.deepcopy(trace)
    modified["otel"]["warnings"].append("display-only change")
    assert fingerprint(Trajectory.model_validate(trace)) == fingerprint(Trajectory.model_validate(modified))
    before = len(client.get("/api/traces").json())
    broken = [files[0], ("files", ("bad.json", json.dumps({"resourceSpans": "invalid"})))]
    assert client.post("/api/import", files=broken).status_code == 422
    assert len(client.get("/api/traces").json()) == before


def test_otel_finish_is_separate_from_snapshot_and_unchanged_schemas_are_linked(envelope):
    from tracelens.trajectories.registry import prepare_failure_trace
    from tracelens.diagnosis.engines.chief.runner import to_chief
    from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
    schema = [{"name": "read", "description": "Unique visible constraint"}]
    first, _, last = spans(envelope)
    for call in (first, last):
        set_attribute(call, "gen_ai.tool.definitions", schema)
    set_attribute(first, "gen_ai.response.finish_reasons", ["length"])
    trace = parsed(envelope)
    trace.outcome = "failed"
    texts = [item["content"] for item in to_unified(trace)["messages"]]
    assert "[Finish reason] length" in texts[1] and "length" not in texts[2]
    assert "Unique visible constraint" in texts[1] and "Same tool definitions as step #1." in texts[3]
    assert "Unique visible constraint" not in texts[3]
    assert texts == [m["content"] for m in to_chief(trace)["history"]]
    assert texts == [m.get("input", m.get("output")) for m in to_agentdebugx(trace)["events"]]
    trace.otel.adapter_version = "otel-genai-v1"
    trace.messages[1].content = "old"
    updated, snapshot = prepare_failure_trace(trace)
    assert trace.messages[1].content == "old" and updated.messages[1].content != "old"
    assert snapshot["version"] == "otel-evidence-v2" and "length" in snapshot["messages"][1]["content"]
    set_attribute(last, "gen_ai.tool.definitions", [{"name": "changed"}])
    assert "changed" in parsed(envelope).runtime_inputs[-1].content


def test_otel_chat_format_preserves_function_request_tool_id_and_refusal(envelope):
    from tracelens.diagnosis.engines.trace.evidence import build_evidence
    from tracelens.trajectories.adapters.otel_genai import _attributes
    first, tool, last = spans(envelope)
    attrs = _attributes(tool["attributes"])
    key = attrs["gen_ai.tool.call.id"]
    start = {"role": "user", "content": "check"}
    action = {"role": "assistant", "content": None,
              "tool_calls": [{"id": key, "function": {"name": "check", "arguments": "{}"}}]}
    result = {"role": "tool", "tool_call_id": key, "content": "observed"}
    set_attribute(first, "gen_ai.input.messages", [start])
    set_attribute(first, "gen_ai.output.messages", [action])
    set_attribute(tool, "gen_ai.tool.call.result", "observed")
    set_attribute(last, "gen_ai.input.messages", [start, action, result])
    set_attribute(last, "gen_ai.output.messages", [{"role": "assistant", "content": "partial", "refusal": "declined"}])
    trace = parsed(envelope)
    assert "check" in trace.messages[1].content and key in trace.messages[1].content
    assert "tool_call_id: " + key in trace.messages[2].content and len(trace.messages[2].source_refs) == 2
    assert "[refusal] declined" in trace.messages[3].content
    assert build_evidence(trace)[0]["final_delivery"] is None


def test_otel_trace_s_separates_error_attributes_from_actual_tool_result(envelope):
    from tracelens.diagnosis.engines.trace.evidence import build_evidence
    _, tool, last = spans(envelope)
    tool["attributes"] += [{"key": "http.response.status_code", "value": {"intValue": "429"}},
                           {"key": "error.type", "value": {"stringValue": "rate_limit"}}]
    set_attribute(last, "gen_ai.response.finish_reasons", ["length"])
    trace = parsed(envelope)
    evidence, _, stats = build_evidence(trace)
    record = evidence["tool_calls"]["T1"]
    assert record["execution"] == {"http_status": 429, "error_type": "rate_limit"}
    assert record["error_recorded"] and "rate_limit" not in record["result"]
    assert "rate_limit" not in trace.messages[2].content
    assert evidence["final_delivery"] is None and stats["delivery"]["reason"] == "intermediate"


def test_parallel_invocations_retain_independent_playground_inputs_and_sources(tmp_path, envelope):
    make_nonlinear(envelope, "parallel")
    first, _, last = spans(envelope)
    for name, call in (("left", first), ("right", last)):
        set_attribute(call, "gen_ai.input.messages", [{"role": "user", "content": name}])
        set_attribute(call, "gen_ai.output.messages", [{"role": "assistant", "content": name+" result"}])
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    files = {"files": ("branches.json", json.dumps(envelope), "application/json")}
    response = client.post("/api/import", files=files)
    assert response.status_code == 200, response.text
    trace_id, = response.json()["trace_ids"]
    data = client.get(f"/api/traces/{trace_id}").json()["data"]
    assert "并发" in data["linear_error"] and not data["task_description"]
    view = client.get(f"/api/traces/{trace_id}/execution").json()
    assert len(view["calls"]) == 3
    assert {r["span_id"] for r in view["message_sources"] if r["primary"]} == {s["spanId"] for s in spans(envelope)}
    for name, call in (("left", first), ("right", last)):
        replay = client.get(f"/api/playground/traces/{trace_id}", params={"span_id": call["spanId"]}).json()
        assert replay["parameters"]["messages"] == [{"role": "user", "content": name}]
        assert replay["original_output"]["message"]["content"] == name+" result"
    other = copy.deepcopy(envelope)
    set_attribute(spans(other)[0], "gen_ai.output.messages", [{"role": "assistant", "content": "changed"}])
    assert fingerprint(parsed(envelope)) != fingerprint(parsed(other))


def test_parallel_delivery_requires_a_single_unambiguous_root_agent_result(envelope):
    from tracelens.diagnosis.engines.trace.evidence import build_evidence
    make_nonlinear(envelope, "parallel")
    first, tool, last = spans(envelope)
    root = copy.deepcopy(first)
    root["spanId"] = "e" * 16
    root["startTimeUnixNano"] = str(int(first["startTimeUnixNano"]) - 10)
    root["endTimeUnixNano"] = str(int(last["endTimeUnixNano"]) + 10)
    attribute(root, "gen_ai.operation.name")["value"] = {"stringValue": "invoke_agent"}
    for span in spans(envelope):
        span["parentSpanId"] = root["spanId"]
    spans(envelope).append(root)
    set_attribute(last, "gen_ai.input.messages", [{"role": "user", "content": "internal subtask"}])
    answer = {"role": "assistant", "content": "approved final result"}
    set_attribute(root, "gen_ai.output.messages", [answer])
    trace = parsed(envelope)
    assert "并发" in trace.linear_error and "order 42" in trace.task_description
    trace.outcome = "succeeded"
    evidence, references, stats = build_evidence(trace)
    assert evidence["final_delivery"]["text"] == answer["content"] and stats["complete_context"]
    assert references["delivery"]["span_id"] == root["spanId"]
    from tracelens.trajectories.conversation_view import conversation_view
    final = conversation_view(trace.model_dump())["turns"][0]["output"]
    assert final["text"] == answer["content"] and final["source"]["span_id"] == root["spanId"]
    set_attribute(root, "gen_ai.output.messages", [answer, {"role": "assistant", "content": "alternative"}])
    assert build_evidence(parsed(envelope))[0]["final_delivery"] is None
    assert conversation_view(parsed(envelope).model_dump())["turns"][0]["output"]["status"] == "unconfirmed"
    set_attribute(root, "gen_ai.output.messages", [answer])
    tool.pop("parentSpanId")
    assert build_evidence(parsed(envelope))[0]["final_delivery"] is None


def test_tool_only_trace_preserves_failures_but_does_not_infer_retries_across_branches(envelope):
    from tracelens.diagnosis.engines.trace.evidence import build_evidence
    first, tool, last = spans(envelope)
    retry = copy.deepcopy(tool)
    retry.update(spanId="e"*16, startTimeUnixNano=last["startTimeUnixNano"], endTimeUnixNano=last["endTimeUnixNano"])
    tool["status"] = {"code": 2}
    spans(envelope)[:] = [tool, retry]
    evidence, _, stats = build_evidence(parsed(envelope))
    assert stats["errors"] == 1 and evidence["recovery_candidates"] == {"T1": []}
    first["attributes"] = []
    first["endTimeUnixNano"] = retry["endTimeUnixNano"]
    spans(envelope).append(first)
    tool["parentSpanId"] = retry["parentSpanId"] = first["spanId"]
    assert build_evidence(parsed(envelope))[0]["recovery_candidates"] == {"T1": ["T2"]}
    retry["startTimeUnixNano"] = tool["startTimeUnixNano"]
    assert build_evidence(parsed(envelope))[0]["recovery_candidates"] == {"T1": []}


@pytest.mark.parametrize("field,item,match", [
    ("links", {}, "links"),
    ("links", [{"traceId": "1"*32, "spanId": "0"*16}], "spanId"),
    ("links", [{"traceId": "bad", "spanId": "a"*16}], "traceId"),
    ("links", [{"traceId": "1"*32, "spanId": "a"*16, "attributes": [False]}], "attribute"),
    ("events", [True], "event"),
    ("events", [{}], "event.name"),
    ("events", [{"name": "tool", "timeUnixNano": "bad"}], "timeUnixNano"),
    ("events", [{"name": "tool", "attributes": [{"key": "state", "value": {"bad": 1}}]}], "AnyValue"),
])
def test_invalid_links_and_events_rejected_on_nonlinear_trace(envelope, field, item, match):
    make_nonlinear(envelope, "parallel")
    spans(envelope)[-1][field] = item
    with pytest.raises(ValueError, match=match):
        parsed(envelope)


def test_event_links_and_diagnosis_refs_have_distinct_source_addresses(envelope):
    from tracelens.trajectories.execution_model import execution_trace
    from tracelens.trajectories.registry import diagnosis_sources
    first = spans(envelope)[0]
    first["spanId"] = "A"*16
    first["links"] = [{"traceId": "e"*32, "spanId": "d"*16}]
    first["events"] = [{"name": "received", "timeUnixNano": first["startTimeUnixNano"],
                        "attributes": [{"key": "items", "value": {"intValue": "2"}}]}]
    trace = parsed(envelope)
    original = trace.messages[0].source_refs[0]
    original.trace_id = original.trace_id.upper()
    original.span_id = original.span_id.upper()
    facts = execution_trace(trace)
    assert facts.spans[0].links == tuple(first["links"])
    assert facts.events[0].attributes == {"items": 2}
    assert facts.events[0].source_refs[0].path == "/events/0"
    assert facts.events[0].time_unix_nano == int(first["startTimeUnixNano"])
    assert facts.step_sources[0].source_ref.path.startswith("/attributes/")
    assert facts.step_sources[0].span_id == "a"*16
    expected = {m.step: {"source_refs": [ref.model_dump() for ref in m.source_refs]} for m in trace.messages}
    assert {step: s.metadata for step, s in diagnosis_sources(trace).items()} == expected
    trace.otel.spans.clear()
    assert {step: s.metadata for step, s in diagnosis_sources(trace).items()} == expected


def test_playground_retains_all_unselected_otel_candidates(envelope):
    from tracelens.api.playground import trace_request
    from tracelens.diagnosis.engines.trace.evidence import build_evidence
    make_nonlinear(envelope, "choices")
    trace = parsed(envelope)
    replay = trace_request({"title": trace.title, "data": trace.model_dump()}, spans(envelope)[0]["spanId"])
    captured = replay["original_output"]
    assert captured["message"]["content"] == json.loads(captured["body"]) == [
        {"role": "assistant", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert build_evidence(trace)[2]["delivery"]["reason"] == "ambiguous_output"


@pytest.mark.parametrize("problem", ["tool_only", "missing", "empty"])
async def test_absent_messages_never_replay_the_index_or_invoke_a_model(tmp_path, envelope, problem):
    from tracelens.api.playground import trace_request
    from tracelens.diagnosis.engines.trace.runner import assess_process_quality
    make_nonlinear(envelope, problem)
    if problem == "empty":
        spans(envelope)[:] = spans(envelope)[:1]
    trace = parsed(envelope)
    replay = trace_request({"title": trace.title, "data": trace.model_dump()}, None)
    assert replay["calls"] == [] and replay["parameters"]["messages"] == [] and replay["original_output"] is None
    trace.outcome = "succeeded"

    async def progress(*_):
        pass

    result = await assess_process_quality(trace, Settings(data_dir=tmp_path), progress)
    assert result["usage"] == {"requests": 0}
    assert result["process_quality"]["efficiency"]["status"] == "insufficient"
