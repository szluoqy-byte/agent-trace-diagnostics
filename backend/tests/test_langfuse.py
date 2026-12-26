"""Round-trip the trace, session, and tabular exports through the public workbench."""

import csv
import io
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from tracelens.config import ROOT, Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.diagnosis.engines.trajdebug.input import to_unified
from tracelens.main import create_app
from tracelens.trajectories.execution_model import execution_trace
from tracelens.trajectories.identity import source_ref
from tracelens.trajectories.ingest import fingerprint, parse_upload
from tracelens.trajectories.registry import prepare_failure_trace, public_formats

TEMPLATE = ROOT / "frontend" / "public" / "templates" / "langfuse-template.json"
SECRET = "MUST_ONLY_APPEAR_IN_ORIGINAL"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(Settings(data_dir=tmp_path)))


def encode(record):
    return json.dumps(record, ensure_ascii=False).encode()


def parse(record):
    trace, = parse_upload(encode(record), "native.json", workbench=True)
    assert trace.format_id == "langfuse"
    return trace


def upload(client, data, filename="capture.json"):
    response = client.post("/api/import", files={"files": (filename, data)})
    assert response.status_code == 200, response.text
    return response.json()["trace_ids"]


def generation(trace_id="one", **kwargs):
    return {"traceId": trace_id, "id": "chat", "type": "GENERATION", "name": "答复",
            "startTime": "2026-05-01T08:00:00+08:00", "endTime": "2026-05-01T00:00:00.123456Z",
            "input": [{"role": "user", "content": f"问题 {trace_id}"}],
            "output": {"role": "assistant", "content": f"答复 {trace_id}"}, **kwargs}


def test_trace_template_preserves_relationships_steps_and_all_four_engine_inputs():
    sample = json.loads(TEMPLATE.read_bytes())
    trace = parse(sample)
    assert trace.task_id == sample["trace"]["id"] and trace.title == "订单配送查询"
    assert trace.outcome == "unknown" and trace.agent_identity.name == "订单助手"
    assert [m.role for m in trace.messages] == ["system", "user", "assistant", "tool", "assistant"]
    assert trace.task_description == trace.messages[1].content == "订单 A123 什么时候到？"
    assert "lookup_eta" in trace.messages[2].content
    assert trace.messages[3].name == "lookup_eta"
    assert trace.messages[4].content == sample["trace"]["output"]
    root, plan, tool, final = (row["id"] for row in sample["observations"])
    facts = execution_trace(trace)
    assert [s.span_id for s in facts.spans] == [root, plan, tool, final]
    assert {s.parent_span_id for s in facts.spans[1:]} == {root}
    assert [s.operation for s in facts.spans] == ["invoke_agent", "chat", "execute_tool", "chat"]
    assert facts.spans[1].end_time_unix_nano - facts.spans[1].start_time_unix_nano == 500_000_000
    assert source_ref(trace) == source_ref(trace.model_dump())
    assert {e.step for e in facts.step_sources if e.primary} == set(range(5))
    assert {(e.span_id, e.field, e.primary) for e in facts.step_sources if e.step == 4} == {
        (root, "output", False), (final, "output", True)}
    assert {(e.span_id, e.field, e.primary) for e in facts.step_sources if e.step == 1} == {
        (root, "input", False), (plan, "input", True)}
    projected, snapshot = prepare_failure_trace(trace.model_copy(update={"outcome": "failed"}))
    assert snapshot is None
    assert len(to_unified(projected)["messages"]) == 5
    events = to_agentdebugx(projected)["events"]
    assert events[3]["metadata"]["span_id"] == tool
    assert events[4]["metadata"]["span_id"] == final and events[4]["agent_name"] == "订单助手"
    history = to_chief(projected)["history"]
    assert history[3]["parent_step"] == 1
    assert all(record.get("parent_step", -1) < i for i, record in enumerate(history))
    evidence, refs, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert evidence["tool_calls"]["T1"]["tool"] == "lookup_eta"
    assert refs["T1"]["step"] == 3 and stats["delivery"]["reason"] == "agent_output"
    assert refs["delivery"]["span_id"] == root and refs["delivery"]["step"] == 4
    assert evidence["final_delivery"]["text"] == sample["trace"]["output"]


def test_legacy_nested_duplicates_and_current_observations_only_export():
    original = json.loads(TEMPLATE.read_bytes())
    sample = deepcopy(original)
    rows = sample["observations"]
    sample["trace"]["observations"] = [dict(row, input=None, output=None) for row in rows]
    rows.reverse()
    assert fingerprint(parse(sample)) == fingerprint(parse(original))
    # v4 download with no top-level trace, plus JSON-encoded ClickHouse fields.
    for row in rows:
        row["traceName"] = "订单配送查询"
        for key in ["input", "output", "modelParameters"]:
            if key in row:
                row[key] = json.dumps(row[key])
    trace = parse({"observations": rows, "scores": [{"value": 1}]})
    assert trace.title == "订单配送查询" and trace.outcome == "unknown"
    assert trace.messages == parse(original).messages
    assert trace.agent_identity.name == "订单助手"


def test_root_with_no_input_does_not_attach_earlier_messages_to_the_final_step():
    sample = json.loads(TEMPLATE.read_bytes())
    sample["observations"][0].pop("input")
    trace = parse(sample)
    history = to_chief(trace.model_copy(update={"outcome": "failed"}))["history"]
    assert all("parent_step" not in item for item in history)
    assert history[-1]["span_kind"] == "LLM"


def test_registry_import_execution_conversation_and_playground(client):
    expected = {"id": "langfuse", "label": "Langfuse", "extensions": [".json", ".jsonl", ".csv"],
                "template": {"file": TEMPLATE.name, "label": "Langfuse JSON"}}
    assert expected in public_formats() and expected in client.get("/api/config").json()["trajectory_formats"]
    trace_id, = upload(client, TEMPLATE.read_bytes())
    assert client.get("/api/trace-library?input_format=langfuse").json()["total"] == 1
    path = f"/api/traces/{trace_id}"
    assert client.get(path + "/original").content == TEMPLATE.read_bytes()
    data = client.get(path).json()["data"]
    assert data["adapter_source"] == {"version": "langfuse-v1", "has_calls": True}
    view = client.get(path + "/execution").json()
    root, plan, tool, answer = view["calls"]
    assert plan["duration_us"] == 500000 and tool["depth"] == 1
    assert answer["raw"]["usageDetails"]["output"] == 14
    assert plan["has_request"] and answer["has_request"] and not root["has_request"]
    summary = client.get(path + "/execution?summary=true").json()
    assert all(not c.keys() & {"raw", "input", "output"} for c in summary["calls"])
    turn, = client.get(path + "/conversation").json()["turns"]
    assert turn["input"]["text"] == data["task_description"]
    assert turn["output"]["source"] == {"span_id": answer["span_id"], "step": 4}
    play = f"/api/playground/traces/{trace_id}"
    result = client.get(play).json()
    assert result["selected_span"] == answer["span_id"]
    assert result["parameters"]["messages"][-1]["tool_call_id"] == "call_eta"
    assert result["parameters"]["temperature"] == 0.1 and result["capture"]["mode"] == "reconstructed"
    assert result["capture"]["original_model"] == "example-chat"
    assert result["original_output"]["message"]["content"] == turn["output"]["text"]
    packet = client.get(play + "/packet", params={"span_id": plan["span_id"], "direction": "request"})
    assert packet.status_code == 200 and "订单 A123" in packet.text
    assert client.get(play, params={"span_id": tool["span_id"]}).status_code == 404


def test_private_scores_credentials_and_evaluator_subtree_never_become_prompt_or_replay(client):
    request = {"messages": [{"role": "user", "content": "查询天气", "metadata": SECRET}],
               "api_key": SECRET, "base_url": SECRET, "stream": True, "headers": {"Authorization": SECRET}}
    data = {"trace": {"id": "one", "metadata": {"answer": SECRET}, "userId": SECRET},
            "observations": [
                generation(input=request, metadata={"answer": SECRET}, modelParameters={"apiKey": SECRET}),
                generation(id="judge", type="EVALUATOR", output=SECRET),
                generation(id="grader", parentObservationId="judge", input=SECRET, output=SECRET),
            ], "comments": [SECRET], "scores": [{"name": SECRET, "value": 0}]}
    trace = parse(data)
    assert trace.outcome == "unknown" and len(trace.adapter_source.calls) == 1
    assert not trace.linear_error and SECRET not in str(trace.model_dump())
    failure = trace.model_copy(update={"outcome": "failed"})
    assert SECRET not in str([to_unified(failure), to_agentdebugx(failure), to_chief(failure)])
    assert SECRET not in str(build_evidence(trace.model_copy(update={"outcome": "succeeded"})))
    trace_id, = upload(client, encode(data))
    path = f"/api/traces/{trace_id}"
    assert client.get(path + "/original").json() == data
    for endpoint in (path, path + "/execution", path + "/conversation", f"/api/playground/traces/{trace_id}"):
        assert SECRET not in client.get(endpoint).text
    changed = {**data, "scores": [{"name": "new", "value": 1}]}
    assert upload(client, encode(changed)) == [trace_id]


def trace_row(trace_id):
    return {"id": trace_id, "name": "trace name", "timestamp": "2026-05-01T12:00:00Z", "sessionId": "shared",
            "input": json.dumps({"query": f"问题 {trace_id}"}), "output": f"答复 {trace_id}", "comments": [SECRET]}


@pytest.mark.parametrize("style", ["array", "session", "api", "observations", "jsonl", "nested"])
def test_multi_trace_originals_are_isolated_and_reimportable(client, style):
    a, b = generation("first"), generation("second")
    rows = [a, b, dict(a, id="tool", type="TOOL", name="lookup", output={"eta": "first"})]
    if style == "jsonl":
        raw = b"\n".join(map(encode, rows)) + b"\n"
    elif style == "array":
        raw = encode([trace_row("first"), trace_row("second")])
    elif style == "session":
        raw = encode({"id": "shared", "traces": [trace_row("first"), trace_row("second")],
                      "comments": ["first and second"]})
    elif style == "api":
        raw = encode({"data": rows, "meta": {"cursor": SECRET}})
    elif style == "observations":
        raw = encode({"observations": rows, "scores": [{"traceId": tid, "comment": tid} for tid in
                                                       ["first", "second"]]})
    else:
        raw = encode([{"id": "first", "observations": [a]}, {"trace": {"id": "second"}, "observations": [b]}])
    filename = "payload.jsonl" if style == "jsonl" else "payload.json"
    first, second = upload(client, raw, filename)
    assert first != second
    for trace_id, own, other in [(first, "first", "second"), (second, "second", "first")]:
        path = f"/api/traces/{trace_id}"
        data = client.get(path).json()["data"]
        assert data["task_id"] == own and data["task_description"] == f"问题 {own}"
        assert data["adapter_source"]["has_calls"] is (style not in ("array", "session"))
        original = client.get(path + "/original")
        assert own in original.text and other not in original.text
        assert upload(client, original.content, filename) == [trace_id]
        if style in ("array", "session"):
            assert client.get(path + "/execution").json()["calls"] == []
            assert client.get(path + "/conversation").json()["turns"][0]["output"]["text"] == f"答复 {own}"
        if style == "jsonl":
            assert original.headers["content-disposition"].endswith('.jsonl"')
            assert [json.loads(line) for line in original.text.splitlines()] == [r for r in rows if r["traceId"] == own]


def csv_bytes(rows, bom=True):
    f = io.StringIO(newline="")
    writer = csv.DictWriter(f, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                         for k, v in row.items()})
    return f.getvalue().encode("utf-8-sig" if bom else "utf-8")


@pytest.mark.parametrize("table", ["observations", "traces"])
def test_csv_task_import_preserves_header_bom_quotes_and_multiline_records(client, table):
    make = generation if table == "observations" else trace_row
    a, b = make("first"), make("second")
    a["output"] = '有逗号,双引号"和换行\r\n下一行'
    raw = csv_bytes([a, b])
    files = {"files": ("export.csv", raw, "text/csv")}
    preview = client.post("/api/import/preview", files=files).json()
    assert [item["input_format"] for item in preview["rows"]] == ["langfuse", "langfuse"]
    assert all(item["outcome"] == "unknown" for item in preview["rows"])
    task = client.post("/api/tasks", json={"name": "CSV 导出的任务", "preview_id": preview["id"],
                                           "unknown_outcome": "succeeded"})
    assert task.status_code == 200, task.text
    trace_ids = upload(client, raw, "export.csv")
    assert trace_ids == [item["id"] for item in client.app.state.store.task_inputs(task.json()["task_id"])]
    for trace_id, row in zip(trace_ids, [a, b], strict=True):
        original = client.get(f"/api/traces/{trace_id}/original")
        assert original.content == csv_bytes([row])
        assert original.headers["content-type"].startswith("text/csv")
        assert original.headers["content-disposition"].endswith('.csv"')
        assert upload(client, original.content, "single.csv") == [trace_id]


def test_csv_large_cell_does_not_change_process_default_or_drop_other_rows():
    old = csv.field_size_limit()
    data = csv_bytes([generation(input="a" * (old + 1))], bom=False)
    single, = parse_upload(data, "capture.csv", workbench=True)
    assert single.original_file.content == data
    assert len(single.task_description) == old + 1
    with pytest.raises(ValueError, match="CSV"):
        parse_upload(data + b"bad,line\n", "bad.csv", workbench=True)
    assert csv.field_size_limit() == old


def test_snake_case_sdk_rows_disjoint_ids_parent_order_utc_and_missing_parent():
    root = {"id": "r", "type": "SPAN", "name": "Container", "trace_id": "sdk",
            "start_time": "2026-05-01 00:00:00", "parent_observation_id": "omitted"}
    child = {"id": "s", "type": "generation", "trace_id": "sdk", "parent_observation_id": "r",
             "start_time": "2026-05-01T08:00:00.001+08:00", "end_time": "2026-05-01T00:00:00.123456Z",
             "input": {"messages": [{"type": "human", "content": "请查询"}]}, "output": {"type": "ai", "content": "已查询"}}
    trace = parse([child, root])
    parent, call = trace.adapter_source.calls
    assert parent.parent_id is None and parent.raw["parentObservationId"] == "omitted"
    assert parent.steps == [] and call.parent_id == parent.span_id == "r"
    assert call.start_offset_us == 1000 and call.end_offset_us == 123456
    assert execution_trace(trace).as_view()["calls"][0]["start_order"] is None
    assert [m.content for m in trace.messages] == ["请查询", "已查询"]


def test_parallel_generations_and_missing_bodies_remain_inspectable_but_not_linear():
    for row in ([generation(), generation(id="other")], generation(input=None, output=None),
                generation(output={"choices": [{"message": {"content": "a"}}, {"message": {"content": "b"}}]})):
        trace = parse(row)
        assert trace.linear_error and execution_trace(trace).spans
        with pytest.raises(ValueError, match="Langfuse"):
            prepare_failure_trace(trace.model_copy(update={"outcome": "failed"}))


def test_parallel_calls_require_an_explicit_choice_and_do_not_imply_delivery(client):
    rows = [generation(output="分支甲"), generation(id="other", output="分支乙")]
    trace_id, = upload(client, encode(rows))
    play = f"/api/playground/traces/{trace_id}"
    result = client.get(play).json()
    assert len(result["calls"]) == 2 and result["selected_span"] is None
    assert result["parameters"]["messages"] == [] and result["original_output"] is None
    chosen = client.get(play, params={"span_id": "other"}).json()
    assert chosen["original_output"]["message"]["content"] == "分支乙"
    assert client.get(f"/api/traces/{trace_id}/conversation").json()["turns"][0]["output"] is None
    evidence, _, _ = build_evidence(parse(rows).model_copy(update={"outcome": "succeeded"}))
    assert evidence["final_delivery"] is None
    wrapped = {"trace": {"id": "one", "output": "已核实的交付"}, "observations": rows}
    explicit, = upload(client, encode(wrapped))
    output = client.get(f"/api/traces/{explicit}/conversation").json()["turns"][0]["output"]
    assert output["text"] == "已核实的交付"


def test_multiple_completion_choices_are_preserved_without_selecting_the_first(client):
    choices = [{"message": {"role": "assistant", "content": option}} for option in ("甲", "乙")]
    trace_id, = upload(client, encode(generation(output={"choices": choices})))
    captured = client.get(f"/api/playground/traces/{trace_id}").json()["original_output"]
    assert json.loads(captured["body"])["choices"] == choices
    assert captured["message"]["content"] == {"choices": choices}


def test_failed_model_envelope_is_not_a_completed_delivery(client):
    row = generation(output={"error": {"message": "模型服务超时"}})
    trace_id, = upload(client, encode(row))
    path = f"/api/traces/{trace_id}"
    assert client.get(path + "/execution").json()["calls"][0]["recorded_issue"] == "error"
    assert client.get(path + "/conversation").json()["turns"][0]["output"]["status"] == "incomplete"
    evidence, _, _ = build_evidence(parse(row).model_copy(update={"outcome": "succeeded"}))
    assert evidence["final_delivery"] is None


def test_error_level_is_not_a_business_verdict_and_does_not_create_a_tool_answer(client):
    tool = {"id": "tool", "traceId": "one", "type": "TOOL", "name": "lookup", "input": {"key": 1},
            "level": "ERROR", "statusMessage": SECRET}
    trace_id, = upload(client, encode([generation(), tool]))
    path = f"/api/traces/{trace_id}"
    data = client.get(path).json()["data"]
    assert data["outcome"] == "unknown" and all(m["role"] != "tool" for m in data["messages"])
    calls = client.get(path + "/execution").json()["calls"]
    assert calls[-1]["recorded_issue"] == "error" and calls[-1]["output"] is None


@pytest.mark.parametrize("invalid", [
    {"trace": {"id": "x"}, "observations": [generation("other")]},
    {"trace": {"id": "x"}, "observations": "bad"},
    {"trace": {"id": "x"}, "observations": [{}]},
    {"trace": {"id": "x"}, "observations": []},
    {"observations": [], "scores": []},
    [generation(), generation(output="conflict")],
    [generation(projectId="a"), generation(projectId="b", id="s")],
    [generation(parentObservationId="x"), generation(id="x", parentObservationId="chat")],
    generation(endTime="2026-04-01T00:00:00Z"),
    generation(startTime="tomorrow"),
    generation(parentObservationId=["chat"]),
    generation(output={"role": "assistant", "tool_calls": 2}),
    generation(id=""),
    generation(traceId=""),
    generation(type="not-an-observation"),
    {"data": [generation(), {"unrelated": True}]},
    {"id": "plain", "name": "generic", "input": "input", "output": "answer"},
    {"messages": [{"role": "user", "content": "hello"}]},
])
def test_invalid_or_unrelated_records_are_rejected_without_partial_import(client, invalid):
    response = client.post("/api/import", files=[("files", ("valid.json", TEMPLATE.read_bytes())),
                                                  ("files", ("invalid.json", encode(invalid)))])
    assert response.status_code == 422, response.text
    assert client.get("/api/trace-library").json()["total"] == 0


def test_responses_handoff_reconstructs_tool_messages_from_items_without_roles(client):
    user = {"role": "user", "content": "转交给客服"}
    call = {"type": "function_call", "call_id": "transfer-1", "name": "handoff", "arguments": "{}"}
    response = {"type": "function_call_output", "call_id": "transfer-1", "output": "已接通"}
    data = {"observations": [
        generation(input=[user], output={"object": "response", "output": [call]}),
        generation(id="support", startTime="2026-05-01T00:00:01Z", endTime="2026-05-01T00:00:02Z",
                   input=[user, call, response], output={"output": [
                       {"type": "reasoning", "summary": SECRET},
                       {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "您好！"}]},
                   ]}),
    ], "scores": []}
    trace = parse(data)
    assert [m.role for m in trace.messages] == ["user", "assistant", "tool", "assistant"]
    assert trace.messages[-1].content == "您好！" and SECRET not in trace.input_json()
    trace_id, = upload(client, encode(data))
    play = client.get(f"/api/playground/traces/{trace_id}").json()
    messages = play["parameters"]["messages"]
    assert messages[1]["tool_calls"][0]["id"] == messages[2]["tool_call_id"] == "transfer-1"
    assert messages[2]["content"] == "已接通"
    assert client.get(f"/api/traces/{trace_id}/conversation").json()["turns"][0]["output"]["text"] == "您好！"


@pytest.mark.parametrize("format", ["parts", "blocks"])
def test_content_parts_and_tool_result_snapshots_do_not_duplicate_events(format):
    args, result = {"order": "123"}, {"eta": "tomorrow"}
    user = {"role": "user", "content": "When?"}
    if format == "parts":
        assistant = {"role": "assistant", "parts": [{"type": "reasoning", "content": SECRET},
                     {"type": "tool_call", "id": "call-1", "name": "lookup", "arguments": args}]}
        tool = {"role": "tool", "parts": [{"type": "tool_call_response", "id": "call-1", "response": result}]}
    else:
        assistant = {"role": "assistant", "content": [{"type": "tool-call", "toolCallId": "call-1",
                     "toolName": "lookup", "input": args}]}
        tool = {"role": "tool", "content": [{"type": "tool-result", "toolCallId": "call-1",
                "output": {"type": "json", "value": result}}]}
    trace = parse([
        generation(input=[user], output=[assistant]),
        {"type": "TOOL", "id": "tool", "traceId": "one", "parentObservationId": "chat",
         "name": "lookup", "input": args, "output": result, "startTime": "2026-05-01T00:00:01Z"},
        generation(id="next", input={"messages": [user, assistant, tool],
                   "tools": [{"name": "lookup", "inputSchema": {"type": "object"}}]},
                   output={"choices": [{"message": {"role": "assistant", "content": "Tomorrow"}}]},
                   startTime="2026-05-01T00:00:02Z", endTime="2026-05-01T00:00:03Z")
    ])
    assert [m.role for m in trace.messages] == ["user", "assistant", "tool", "assistant"]
    assert "call-1" in trace.messages[2].content and SECRET not in trace.input_json()
    final = trace.adapter_source.calls[-1].input
    assert final["messages"][2]["tool_call_id"] == "call-1"
    assert final["tools"] == [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]


def test_same_question_in_two_turns_and_move_from_history_to_current_turn():
    user = {"role": "user", "content": "确认了吗？"}
    prior = {"role": "assistant", "content": "正在确认"}
    trace = parse(generation(input=[user, prior, user], output="已确认"))
    assert [m.content for m in trace.messages] == ["确认了吗？", "正在确认", "确认了吗？", "已确认"]
    assert trace.messages[1].judgable is False and trace.messages[-1].judgable is not False


@pytest.mark.parametrize("first_id", ["a", None])
def test_identical_tool_results_keep_distinct_ids_and_only_count_observed_execution(first_id):
    user = {"role": "user", "content": "确认两张工单"}
    requests = {"role": "assistant", "tool_calls": [
        {"id": key, "type": "function", "function": {"name": "confirm", "arguments": json.dumps({"id": key})}}
        for key in ("a", "b")]}
    results = [{"role": "tool", "tool_call_id": key, "content": "ok"} for key in ("a", "b")]
    trace = parse([
        generation(input=[user], output=requests),
        {"type": "TOOL", "id": "one-call", "name": "confirm", "traceId": "one", "toolCallId": first_id,
         "startTime": "2026-05-01T00:00:01Z", "input": {"id": "a"}, "output": "ok"},
        generation(id="next", input=[user, requests, *results], output="均已确认",
                   startTime="2026-05-01T00:00:02Z", endTime="2026-05-01T00:00:03Z"),
    ])
    first, second = [m for m in trace.messages if m.role == "tool"]
    assert first.source_step == "one-call:output"
    assert second.judgable is False and "tool_call_id: b" in second.content
    evidence, _, _ = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert list(evidence["tool_calls"]) == ["T1"]


def test_compacted_media_keeps_each_new_image_and_replays_the_actual_placeholder():
    image = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a"}}]}
    placeholder = {"role": "user", "content": "<image>"}
    seen = {"role": "assistant", "content": "已接收"}
    trace = parse([generation(input=[image], output=seen),
                   generation(id="next", startTime="2026-05-01T00:00:01Z", endTime="2026-05-01T00:00:02Z",
                              input=[placeholder, seen, image], output="没有变化")])
    assert [m.role for m in trace.messages] == ["user", "assistant", "user", "assistant"]
    assert trace.messages[0].content == trace.messages[2].content
    assert trace.adapter_source.calls[-1].input["messages"][0] == placeholder


def test_restored_filtered_record_is_reimportable_if_only_the_stored_capture_remains(client):
    trace, = parse_upload(TEMPLATE.read_bytes(), TEMPLATE.name)
    assert trace.original_file is None
    trace_id = client.app.state.store.add_trace(trace)["id"]
    export = client.get(f"/api/traces/{trace_id}/original")
    assert fingerprint(parse(export.json())) == fingerprint(trace)


def test_interleaved_multirow_csv_and_legacy_sources_keep_their_own_bytes(client):
    a, b = generation("first"), generation("second")
    tool = dict(a, id="lookup", type="TOOL", input={"case": "first"}, output="result")
    ids = upload(client, csv_bytes([a, b, tool]), "observations.csv")
    assert client.get(f"/api/traces/{ids[0]}/original").content == csv_bytes([a, tool])
    assert client.get(f"/api/traces/{ids[1]}/original").content == csv_bytes([b])
    other = json.loads((TEMPLATE.parent / "deepagent-template.json").read_bytes())
    first, second = upload(client, encode([other, a]))
    captures = [client.get(f"/api/traces/{key}/original").json() for key in (first, second)]
    assert a in captures and other in captures
