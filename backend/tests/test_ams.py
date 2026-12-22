"""AMS session boundaries, message identity and tool evidence."""

import json
from pathlib import Path

import pytest

from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.trajectories.conversation_view import conversation_view
from tracelens.trajectories.execution_model import SourceRef, execution_trace
from tracelens.trajectories.ingest import fingerprint, parse_upload
from tracelens.trajectories.registry import diagnosis_sources


def parse(rows):
    return parse_upload(json.dumps(rows).encode(), "renamed.json", workbench=True)


def msg(key, created, text, *, parent=None, tools=(), session="conversation", **fields):
    info = {"role": "assistant" if parent else "user", "id": key, "session_id": session,
            "time": {"created": created}, **fields}
    if parent:
        info.update(parent_id=parent, finish="tool-calls" if tools else "stop")
        info["time"]["completed"] = created + 99
    parts = [{"type": "text", "text": text}] if text else []
    return {"info": info, "parts": parts + list(tools)}


def node(flow, start, prompt, *messages, **fields):
    return {"type": "node", "process_data": {"node_type": "deepagent"}, "id": "reused",
            "flow_id": flow, "session_id": "workflow", "start_time": start, "input_type": "run",
            "inputs": {"message": prompt}, "status": "succeeded" if messages else "inited",
            "outputs": {"output": list(messages)} if messages else {}, **fields}


def tool(key, start, end, **metadata):
    return {"id": key, "type": "tool", "tool": "lookup", "call_id": f"request-{key}",
            "state": {"time": {"start": start, "end": end}, "status": "completed",
                      "input": {"query": key, "api_key": "PRIVATE"}, "output": f"result-{key}",
                      "metadata": {"output": f"result-{key}", **metadata}}}


def test_multi_turn_interrupt_resume_with_missing_user_and_repeated_prompt():
    first = [msg("user-1", 110, "same"), msg("reply-1", 120, "first", parent="user-1")]
    second = [msg("ask", 320, "", parent="user-2", tools=[tool("question", 330, 400)]),
              msg("reply-2", 440, "second", parent="user-2")]
    rows = [node("one", 100, "same"), node("one", 100, "same", *first),
            node("two", 310, "same"), node("two", 310, "same", status="succeeded"),
            node("two", 401, "same", input_type="question"),
            node("two", 400, "same", *second, input_type="question")]
    for records in (rows, list(reversed(rows))):
        trace, = parse(records)
        assert trace.task_id == "conversation" and trace.agent_identity.name == "TroubleshootingAgent"
        assert trace.outcome == "unknown" and trace.adapter_source.payload["records"] == records
        assert [m.source_step for m in trace.messages] == ["user-1", "reply-1", "user-2", "ask", "question", "reply-2"]
        assert [r["output"]["text"] for r in conversation_view(trace.model_dump())["turns"]] == ["second", "first"]
        model = execution_trace(trace)
        assert model.spans[2].source_refs == (SourceRef(records.index(rows[2]) + 1, "/inputs/message"),)
        assert model.spans[2].start_time_unix_nano == 310_000_000
        assert model.spans[3].parent_span_id == "user-2"
        assert diagnosis_sources(trace)[4].parent_step == 3
        assert model.spans[4].parent_span_id == "ask"
        assert model.spans[4].source_refs[0].path == "/outputs/output/0/parts/0"


def test_parallel_tools_keep_return_order_exit_and_private_metadata_separate():
    user = msg("u", 100, "task", system="earlier context")
    actions = msg("call", 200, "", parent="u", tools=[
        tool("slow", 210, 280, exit="2"), tool("fast", 220, 230, truncated=True),
    ], tokens={"input": 12, "output": 5})
    actions["parts"].append({"type": "reasoning", "text": "PRIVATE"})
    end = msg("answer", 300, "reply", parent="u")
    row = {"status": "succeeded", "outputs": {"output": [user, actions, end]}}
    trace, = parse([row])
    assert trace.agent_identity.name == "NOCCowork" and trace.task_description == "task"
    assert [m.role for m in trace.messages] == ["system", "user", "assistant", "tool", "tool", "assistant"]
    assert trace.messages[0].judgable is False
    assert [m.source_step for m in trace.messages[3:5]] == ["fast", "slow"]
    assert trace.messages[4].content.count("result-slow") == 1 and '"exit_code":2' in trace.messages[4].content
    view = execution_trace(trace, hydrate=True)
    assert [s.span_id for s in view.spans[3:5]] == ["slow", "fast"]
    assert view.spans[2].attributes["gen_ai.usage.input_tokens"] == 12
    assert view.spans[3].as_call()["raw"] == actions["parts"][0]
    assert view.spans[3].attributes["gen_ai.tool.call.id"] == "request-slow"
    assert view.spans[3].start_time_unix_nano == 210_000_000
    assert view.spans[3].end_time_unix_nano == 280_000_000
    assert diagnosis_sources(trace)[4].event_type == "error"
    evidence, refs, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert stats["errors"] == 1 and stats["efficiency_coverage"]["unavailable_payload"] == 1
    assert refs["T1"]["step"] == 4 and evidence["tool_calls"]["T1"]["execution"]["exit_code"] == 2
    assert "T2" not in evidence["efficiency_candidates"]
    assert "PRIVATE" not in str([trace.input_json(), evidence])


def test_incremental_snapshots_and_distinct_sessions():
    u = msg("u", 10, "task")
    lookup = msg("a", 20, "working", parent="u", tools=[tool("k", 30, 40)])
    partial = {"outputs": {"output": [u, lookup]}}
    incomplete, = parse(partial)
    assert conversation_view(incomplete.model_dump())["turns"][0]["output"]["status"] == "incomplete"
    assert not build_evidence(incomplete)[0]["final_delivery"]
    final = {"outputs": {"output": [u, lookup, msg("b", 200, "done", parent="u")]}}
    other = {"outputs": {"output": [msg("u", 10, "another", session="other")]}}
    lines = "\n".join(json.dumps(row) for row in [partial, other, final]).encode()
    trace, separate = parse_upload(lines, "batch.jsonl", workbench=True)
    assert [m.source_step for m in trace.messages] == ["u", "a", "k", "b"]
    assert trace.task_id != separate.task_id and len(separate.messages) == 1
    assert trace.agent_identity.key == separate.agent_identity.key
    assert len(trace.adapter_source.payload["records"]) == 2
    assert fingerprint(trace) == fingerprint(parse([partial, final])[0])


def test_unanswered_new_turn_cannot_borrow_an_earlier_delivery():
    trace, = parse({"outputs": {"output": [
        msg("u", 100, "first"), msg("a", 200, "completed", parent="u"), msg("u2", 300, "later"),
    ]}})
    assert conversation_view(trace.model_dump())["turns"][0]["output"] is None
    assert build_evidence(trace)[0]["final_delivery"] is None


@pytest.mark.parametrize("row,reason", [
    (node("missing", 1, "prompt"), "完整会话"),
    ({"outputs": {"output": [msg("a", 1, "one"), msg("b", 2, "two", session="other")]}}, "多个底层会话"),
    ({"outputs": {"output": [{"info": {}, "parts": []}]}}, "info.id"),
    ({"outputs": {"output": [msg("a", 1, "one"), msg("b", 2, "", parent="a", tools=[{"type": "tool"}])]}}, "工具调用"),
])
def test_bad_capture_rejected(row, reason):
    with pytest.raises(ValueError, match=reason):
        parse(row)


@pytest.mark.parametrize("file,format_id", [
    ("ams-noc-cowork-template.json", "ams_noc_cowork"),
    ("ams-troubleshooting-template.json", "ams_troubleshooting"),
])
def test_public_ams_templates(file, format_id):
    path = Path(__file__).resolve().parents[2] / "frontend" / "public" / "templates" / file
    trace, = parse_upload(path.read_bytes(), "capture.json", workbench=True)
    assert trace.format_id == format_id and trace.outcome == "unknown"
    assert build_evidence(trace)[0]["final_delivery"]["text"]
