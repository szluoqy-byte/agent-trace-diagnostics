"""Exercise both additional waivers and reject near misses with the same vote counts."""

from copy import deepcopy
import json

import pytest

from test_deepagent import completion, export, span
from test_quality import report as quality_report, workspace
from test_review_policy import diagnosis
from test_trajdebug import pipeline_trace
from tracelens.diagnosis.attribution_check import check_attribution
from tracelens.diagnosis.review_policy import review_decision, review_issue
from tracelens.diagnosis.synthesis import project_synthesis
from tracelens.trajectories.ingest import parse_upload
from tracelens.workflows.discovery.scope import collect_case


def delegation(*, result="<task_result>\n\n</task_result>", target="worker", call_id="run", parent="first"):
    prompt = {"role": "user", "content": "请委托数据助手导出表格"}
    call = {"id": "run", "function": {"name": "task", "arguments": json.dumps({"subagent_type": target})}}
    response = "数据助手没有返回文件。需要改用其他方式吗？"
    spans = [
        {**span("main", "AGENT", 0, 60, request={"message": prompt["content"]},
                response={"info": {"finish": "stop"}}), "service_name": "dispatcher"},
        span("first", "STEP", 1, 30, parent="main"),
        span("send", "LLM", 2, 5, parent="first", request={"messages": [prompt]},
             response=completion(None, "tool_calls", tool_calls=[call])),
        {**span("worker", "AGENT", 6, 45, parent=parent), "attributes": {
            "error": "aborted", "tool.type": "task", "gen_ai.agent.name": "worker"}},
        {**span("abort", "STEP", 7, 20, parent="worker"),
         "attributes": {"gen_ai.agent.step.finish_reason": "aborted"}},
        span("second", "STEP", 31, 55, parent="main"),
        span("reply", "LLM", 32, 40, parent="second", response=completion(response, "stop"),
             request={"messages": [prompt, {"role": "assistant", "tool_calls": [call]},
                                   {"role": "tool", "tool_call_id": call_id, "content": result}]}),
    ]
    trace, = parse_upload(json.dumps(export(spans)).encode(), "delegate.json")
    trace.outcome = "failed"
    indexes = {msg.source_step.split(":")[0]: msg.step for msg in trace.messages}
    return trace, indexes, response


def saved_report(trace, indexes, output, *, split):
    report = diagnosis("HHH" if split else "HLH")
    a, b, c = (indexes["reply"], indexes["abort"], indexes["reply"]) if split else (
        indexes["worker"], indexes["send"], indexes["reply"])
    report["attribution"]["critical_step"] = a
    report["evidence"] = []
    for name, step, text in [("agentdebugx", b, "[Finish reason]\naborted"), ("chief", c, output)]:
        engine = report["engine_runs"][name]["report"]
        engine["attribution"]["critical_step"] = step
        engine["evidence"][0].update(step=step, quote=text)
    excerpt = trace.messages[a].content.split("[Output]")[0].strip()
    ref = {"step": a, "quote": excerpt, "source_kind": "original", "original_matched": True,
           "engine": "trajdebug", "role": "candidate"}
    report["synthesis"].update(critical_step=a, model_recommendation={"step": a, "reason": "关键步骤"},
                               summary="子任务中断，未能交付文件。", evidence=[ref],
                               diagnosis={"root_cause": "子任务中断，未能交付文件。",
                                          "causal_chain": [{"event": "执行请求", "evidence": ref}]})
    report = project_synthesis(report)
    report["attribution_check"] = check_attribution(trace, report)
    return report


def test_only_a_cited_failure_field_can_replace_a_missing_engine_excerpt():
    trace, indexes, output = delegation()
    report = saved_report(trace, indexes, output, split=False)
    data = trace.model_dump()
    assert review_issue(report, data=data) is None
    assert review_issue(report) == "missing_engine_evidence"
    ref = report["synthesis"]["diagnosis"]["causal_chain"][0]["evidence"]
    for change in ({"engine": "chief"}, {"quote": "[Span]"}, {"source_kind": "compressed"},
                   {"role": "context"}, {"original_matched": False}):
        original = dict(ref)
        ref.update(change)
        assert review_issue(report, data=data)
        ref.update(original)
    report["attribution_check"]["notes"] = [{"code": "possible_recovery"}]
    assert review_issue(report, data=data) == "possible_recovery"


@pytest.mark.parametrize("role,body,eligible", [
    ("tool", {"status": "failed", "error": "timeout"}, True),
    ("tool", {"success": False, "error": "timeout"}, True),
    ("user", {"status": "failed", "error": "timeout"}, False),
    ("assistant", {"status": "failed", "error": "timeout"}, False),
    ("tool", {"status": "ok", "request": {"status": "failed"}}, False),
    ("tool", {"status": "failed", "success": True}, False),
    ("tool", {"text": "[Error]\naborted"}, False),
])
def test_structured_tool_failures_require_a_real_tool_result(role, body, eligible):
    report = diagnosis("HML", missing=("trajdebug",))
    messages = pipeline_trace().model_dump()["messages"]
    messages[1].update(role=role, content=json.dumps(body))
    ref = report["synthesis"]["diagnosis"]["causal_chain"][0]["evidence"]
    ref.update(engine="trajdebug", quote=messages[1]["content"])
    assert (review_issue(report, messages=messages) is None) == eligible


def test_three_highs_require_two_directly_cited_candidates_in_the_same_causal_chain():
    messages = pipeline_trace().model_dump()["messages"]
    report = diagnosis("HHH", (1, 1, 3))
    assert review_issue(report, messages=messages) == "conflicting_support"
    chain = report["synthesis"]["diagnosis"]["causal_chain"]
    chain[0]["evidence"].update(report["evidence"][0], engine="trajdebug")
    other = report["engine_runs"]["chief"]["report"]["evidence"][0]
    chain.append({"event": "主答复确认已退款", "evidence": {**other, "engine": "chief", "role": "candidate"}})
    assert review_issue(report, messages=messages) is None
    chain[-1]["evidence"]["role"] = "context"
    assert review_issue(report, messages=messages) == "conflicting_support"
    chain[-1]["evidence"]["role"] = "candidate"
    messages[3]["content"] = "不相干的原文"
    assert review_issue(report, messages=messages) == "conflicting_support"


@pytest.mark.parametrize("options", [
    {"target": "another-worker"}, {"call_id": "another-call"}, {"parent": "second"},
    {"result": "<task_result>处理成功</task_result>"}, {"result": "示例 <task_result></task_result>"},
])
def test_same_votes_without_matching_call_or_empty_result_remain_pending(options):
    trace, indexes, output = delegation(**options)
    report = saved_report(trace, indexes, output, split=True)
    assert review_issue(report, data=trace.model_dump()) == "conflicting_support"


def test_ambiguous_or_recovered_delegation_is_not_proof_of_linkage():
    trace, indexes, output = delegation()
    report = saved_report(trace, indexes, output, split=True)
    data = trace.model_dump()
    messages = data["messages"]
    reply = messages[indexes["reply"]]
    original = reply["content"]
    reply["content"] = original.replace("tool_call_id: run", "tool_call_id: unrelated")
    # A partial candidate quote must not link two different tool results.
    report["synthesis"]["diagnosis"]["causal_chain"][0]["evidence"]["quote"] = "[Span]"
    assert review_issue(report, data=data) == "conflicting_support"
    reply["content"] = original
    messages.append({"role": "assistant", "step": len(messages), "source_step": "later", "content": "已恢复"})
    assert review_issue(report, data=data) == "conflicting_support"
    messages.pop()
    spans = data["deepagent"]["spans"]
    worker = next(s for s in spans if s["span_id"] == "worker")
    spans.append({**worker, "span_id": "second-worker"})
    assert review_issue(report, data=data) == "conflicting_support"


def test_delegated_failure_can_be_either_the_majority_or_the_other_candidate():
    trace, indexes, output = delegation()
    report = saved_report(trace, indexes, output, split=True)
    step = indexes["abort"]
    report["attribution"]["critical_step"] = step
    report["synthesis"]["critical_step"] = step
    ref = report["synthesis"]["diagnosis"]["causal_chain"][0]["evidence"]
    ref.update(step=step, quote=trace.messages[step].content)
    assert review_issue(report, data=trace.model_dump()) is None


def test_linked_candidates_require_both_citations_and_do_not_override_other_conflicts():
    trace, indexes, output = delegation()
    report = saved_report(trace, indexes, output, split=True)
    data = trace.model_dump()
    assert review_decision(report, data=data).chain
    for engine in ("chief", "agentdebugx"):
        copy = deepcopy(report)
        copy["engine_runs"][engine]["report"]["evidence"].clear()
        assert review_issue(copy, data=data) == "conflicting_support"
    report["synthesis"]["assessments"]["trajdebug"]["support"] = "medium"
    assert review_issue(report, data=data) == "conflicting_support"
    report["attribution_check"]["notes"] = [{"code": "later_failure"}]
    assert review_issue(report, data=data) == "later_failure"


@pytest.mark.parametrize("split", [False, True])
def test_review_evidence_is_shared_across_surfaces_and_uses_the_original_snapshot(workspace, split):
    client, store = workspace
    trace, indexes, output = delegation()
    report = saved_report(trace, indexes, output, split=split)
    report["input_snapshot"] = {"messages": trace.model_dump()["messages"]}
    trace_id = store.add_trace(trace)["id"]
    task = client.post("/api/tasks", json={"name": "委托", "trace_ids": [trace_id],
                                           "diagnosis_mode": "deep", "start": True}).json()
    base = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
    jid = store.run_rows(task["run_id"])[0]["job_id"]
    path = "/api/jobs/" + jid
    store.update(jid, status="completed", result=report)
    assert client.get(base + "/traces?review=waived").json()["total"] == 1
    detail = client.get(path).json()
    assert detail["review_status"] == "waived" and not detail["review_reasons"]
    exported = client.get(path + "/export").json()["job"]
    assert exported["review_status"] == "waived" and exported["result"] == detail["result"]
    markdown = client.get(path + "/export?format=md").text
    assert "结论状态：推荐采用" in markdown
    release = {"agent": store.agent_catalog()[0]["key"], "agent_version": ""}
    preview = client.post("/api/discovery-tasks/preview", json=release).json()
    record, = preview["records"]
    assert record["source"] == "ai" and not record.get("review_reasons")
    assert not quality_report(client)["current"]["rows"][0]["notes"]
    if split:
        chain = detail["result"]["synthesis"]["diagnosis"]["causal_chain"]
        assert [item["evidence"]["step"] for item in chain] == [indexes["abort"], indexes["reply"]]
        assert chain[-1]["evidence"]["quote"] == output
        _, case = collect_case(trace.model_dump(), report, {}, include_path=True)
        assert all(item["event"] in markdown and item["event"] in case["diagnosis_path"] for item in chain)
    assert store.job(jid)["result"] == report
    for decision, expected in (("rejected", "rejected"), ("reset", "waived")):
        assert client.post(base + "/reviews", json={"trace_ids": [trace_id], "decision": decision}).is_success
        assert client.get(path).json()["review_status"] == expected
    report["input_snapshot"]["messages"][indexes["abort" if split else "worker"]]["content"] = "无匹配原文"
    store.update(jid, result=report)
    assert client.get(base + "/traces?review=pending").json()["total"] == 1
    assert client.get(path).json()["review_status"] is None
