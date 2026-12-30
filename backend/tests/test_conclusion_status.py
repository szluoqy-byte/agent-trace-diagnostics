"""Conclusion suggestions are derived from saved evidence, independently of human actions."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_quality import workspace
from test_review_policy import diagnosis
from test_trajdebug import pipeline_trace
from tracelens.diagnosis.review_evidence import _same_failure, anchored
from tracelens.diagnosis.review_policy import review_issue, review_reasons
from tracelens.workflows.discovery.scope import collect_case


def citation(step, content, role="candidate"):
    return dict(step=step, quote=content, start=0, end=len(content), original_matched=True, role=role)


def current():
    trace = pipeline_trace()
    data = trace.model_dump()
    data["agent_identity"] = {"key": "merchant", "name": "refund"}
    report = diagnosis(steps=(1, 1, 1))
    ref = citation(1, trace.messages[1].content)
    report["synthesis"] = dict(strategy="lightweight_v1", selection_policy="r107", status="completed",
                               critical_step=1, summary="退款未核对批准记录", preferred_engine="agentdebugx",
                               diagnosis={"root_cause": "退款未核对批准记录"}, evidence=[ref])
    for run in report["engine_runs"].values():
        member = run.get("report") or report
        member["root_selection"] = dict(original_step=1, original_cited=True, changed=False)
        member["evidence"] = [ref.copy()]
    report["root_selection"]["original_cited"] = False
    report["attribution_check"] = {"notes": [dict(code="shared_review", message="补充引文", steps=[1])],
                                   "needs_review": True}
    return data, report


def test_only_a_grounded_competing_cause_requires_review():
    data, report = current()
    assert review_issue(report, data=data) is None
    assert not review_reasons(report, data=data)
    assert collect_case(data, report, {})[1]["source"] == "ai"
    report["comparison"]["state"] = "different"
    report["attribution"]["critical_step"] = 3
    report["evidence"] = [citation(3, "unknown")]
    assert review_issue(report, data=data) is None
    report["evidence"] = [citation(3, data["messages"][3]["content"])]
    assert review_issue(report, data=data) == "different"
    reason, = review_reasons(report, data=data)
    assert reason["steps"] == [1, 3] and "冲突" in reason["message"]
    assert "补充" not in reason["message"]
    assert collect_case(data, report, {})[1]["source"] == "ai_unsettled"
    report["root_selection"]["explanation_status"] = "step_only"
    assert review_issue(report, data=data) is None
    report["synthesis"]["diagnosis"].clear()
    assert review_issue(report, data=data) == "missing_root"


@pytest.mark.parametrize("code", ["later_failure", "possible_recovery"])
def test_later_execution_risk_takes_priority_over_shared_citation(code):
    data, report = current()
    report["attribution_check"]["notes"].append(dict(code=code, message="检查后续结果", steps=[1, 2]))
    # A stale note has no authority over the saved events.
    assert review_issue(report, data=data) is None
    if code == "later_failure":
        data["messages"][1].update(role="assistant", content="调用工具读取记录")
        data["messages"][2].update(role="tool", name="payment", content="error: gateway timeout")
    else:
        data["messages"][1].update(role="tool", name="read", content='{"arguments":{"id":1},"success":false}')
        data["messages"][2].update(role="tool", name="read", content='{"arguments":{"id":1},"success":true}')
    report["synthesis"]["evidence"] = [citation(1, data["messages"][1]["content"])]
    assert review_issue(report, data=data) == code
    reason, = review_reasons(report, data=data)
    assert reason["code"] == code and reason["steps"] == [1, 2]


@pytest.mark.parametrize("single", [True, False])
def test_shared_or_single_claim_needs_only_its_own_verified_citation(single):
    data, report = current()
    for r in report["engine_runs"].values():
        (r.get("report") or report)["root_selection"]["changed"] = True
    if single:
        for key in ("engine_runs", "comparison", "synthesis", "attribution_check"):
            report.pop(key)
    source = report if single else report["synthesis"]
    assert review_issue(report, data=data) is None
    source["evidence"].append(citation(0, data["messages"][0]["content"], "support"))
    assert review_issue(report, data=data) is None
    source["evidence"].append(citation(2, "refunded", "support"))
    assert review_issue(report, data=data) is None
    report["input_snapshot"] = {"messages": deepcopy(data["messages"])}
    report["input_snapshot"]["messages"][2]["content"] = "not processed"
    assert review_issue(report, data=data) is None
    source["evidence"][0]["start"] = 10
    assert review_issue(report, data=data) == "missing_quote"


def test_structured_single_failure_requires_direct_receipt_and_rejects_input_echo():
    data, report = current()
    for key in ("engine_runs", "comparison", "synthesis", "attribution_check"):
        report.pop(key)
    report["attribution"]["critical_step"] = 2
    receipt = '{"success":false,"error":"missing approval"}'
    data["messages"][2]["content"] = receipt
    report["evidence"] = [citation(2, receipt)]
    assert review_issue(report, data=data) is None
    data["messages"][2]["content"] = '{"success":true,"request":' + receipt + '}'
    assert review_issue(report, data=data)
    content = '[Span]\n{}\n\n[Input]\n' + receipt + '\n\n[Output]\nok\n\n[Span status code]\n0'
    start = content.index(receipt)
    assert not anchored(dict(citation(2, receipt), start=start, end=start+len(receipt)), 2, content)


def test_error_propagation_and_identical_retries_require_execution_links():
    error = "service failed to deserialize the price list"
    def call(name, parent, message=error, request="read prices", finish=None):
        return SimpleNamespace(span_id=name, name="query", operation="tool", parent_span_id=parent,
                               input=request, output={}, attributes={"error": message},
                               as_call=lambda: {"finish_reason": finish})
    selected = call("a", "parent")
    assert _same_failure(selected, call("b", "parent"))
    assert not _same_failure(selected, call("b", "other"))
    assert not _same_failure(selected, call("b", "parent", request="read stock"))
    assert not _same_failure(selected, call("b", "parent", "other failure"))
    assert _same_failure(selected, call("parent", "root", "caused by " + error))
    assert not _same_failure(selected, call("parent", "root", "timeout"))
    blocked = call("a", "parent", None, finish="ai_security_guard_input")
    assert _same_failure(blocked, call("parent", "root", None, finish="content-filter"))
    assert not _same_failure(blocked, call("parent", "root", None, finish="failed"))


def test_persisted_decision_matches_library_filters_markdown_and_reset(workspace):
    client, store = workspace
    tid = store.add_trace(pipeline_trace())["id"]
    task = client.post("/api/tasks", json={"name": "refund", "diagnosis_mode": "deep",
                                           "trace_ids": [tid], "start": True}).json()
    url = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
    jid = store.run_rows(task["run_id"])[0]["job_id"]
    job = "/api/jobs/" + jid
    _, raw = current()
    store.update(jid, status="completed", result=raw)

    def verify(status, label, human):
        rows = client.get(url+"/traces").json()
        assert rows["counts"]["review_confirmed"] == human and not rows["counts"]["review_pending"]
        assert client.get(url+"/traces?review=human").json()["total"] == human
        assert rows["items"][0]["review_status"] == client.get(job).json()["review_status"] == status
        assert client.get("/api/trace-library").json()["items"][0]["review_status"] == status
        assert "结论状态：" + label in client.get(job + "/export?format=md").text

    verify("waived", "推荐采用", 0)
    assert client.post(job+"/reviews", json=dict(decision="modified", critical_step=2,
                                                  summary="未收到批准回执", category="审批")).is_success
    verify("modified", "人工确认", 1)
    for decision, key, label, human in [("confirmed", "confirmed", "人工确认", 1), ("rejected", "rejected", "—", 0),
                                         ("reset", "waived", "推荐采用", 0)]:
        assert client.post(url+"/reviews", json=dict(trace_ids=[tid], decision=decision)).is_success
        verify(key, label, human)
    assert store.job(jid)["result"] == raw
