"""Paired controls for four review reasons, without calls or fixture-specific heuristics."""

from copy import deepcopy
import json

import pytest

from test_conclusion_status import citation, current
from test_quality import workspace
from test_trajdebug import pipeline_trace
from tracelens.diagnosis.review_policy import job_review_status, review_issue, review_reasons
from tracelens.evaluation.conclusion_replay import baseline_issue


def primary(data, report, content, role="assistant", name=""):
    data["messages"][1].update(role=role, content=content, name=name)
    report["synthesis"]["evidence"] = [citation(1, content)]


def receipt(key, success):
    return json.dumps({"arguments": {"id": key}, "success": success})


@pytest.mark.parametrize("old", ["incomplete", "unresolved", "same_step", "aligned", "different"])
def test_coverage_metadata_cannot_request_review_without_a_risk(old):
    data, report = current()
    report["comparison"]["state"] = old
    report["engine_runs"]["chief"]["status"] = "failed"
    report["engine_runs"]["agentdebugx"]["report"]["evidence"] = []
    report["root_selection"]["changed"] = True
    report["attribution_check"]["notes"].extend(
        {"code": key} for key in ("incomplete_evidence", "shared_review", "unknown"))
    saved = deepcopy(report)
    assert not review_reasons(report, data=data)
    assert job_review_status({"result": report, "status": "completed"}, [], data=data) == "waived"
    assert report == saved


def test_frozen_offline_baseline_and_live_rule_handle_the_same_correction_differently():
    data, report = current()
    for run in report["engine_runs"].values():
        (run.get("report") or report)["root_selection"]["changed"] = True
    assert baseline_issue(report, data) == "shared_only"
    assert review_issue(report, data=data) is None


def test_only_a_verified_chain_resolves_different_explanations():
    data, report = current()
    rival = citation(3, data["messages"][3]["content"])
    report["attribution"]["critical_step"] = 3
    report["evidence"] = [rival]
    saved = report["synthesis"]
    assert review_issue(report, data=data) == "different"
    saved["diagnosis"]["causal_chain"] = [
        {"event": "未授权退款", "evidence": saved["evidence"][0]},
        {"event": "告知已退款", "evidence": {**rival, "start": 99}},
    ]
    assert review_issue(report, data=data) == "different"
    saved["diagnosis"]["causal_chain"][1]["evidence"] = rival
    assert review_issue(report, data=data) is None
    saved["diagnosis"].pop("causal_chain")
    report["attribution"]["summary"] = saved["diagnosis"]["root_cause"]
    assert review_issue(report, data=data) is None


@pytest.mark.parametrize("source", ["user", "system", "compressed", "support", "wrong_offset", "step_only"])
def test_root_requires_an_action_quote_and_an_explanation(source):
    data, report = current()
    ref = report["synthesis"]["evidence"][0]
    if source in ("user", "system"):
        data["messages"][1]["role"] = source
    elif source == "step_only":
        report["synthesis"]["explanation_status"] = "step_only"
    else:
        ref.update({"compressed": {"source_kind": "compressed"}, "support": {"role": "support"},
                    "wrong_offset": {"end": 1}}[source])
    reason, = review_reasons(report, data=data)
    assert reason["steps"] == [1]
    assert reason["code"] == ("missing_root" if source == "step_only" else "missing_quote")


def test_other_failure_must_be_distinct_and_unrecovered():
    data, report = current()
    primary(data, report, receipt(7, False), "tool", "write")
    retry = data["messages"][2]
    retry.update(role="tool", name="write", content=receipt(7, False))
    assert review_issue(report, data=data) is None
    retry.update(name="notify", content=receipt(8, False))
    assert review_issue(report, data=data) == "later_failure"
    data["messages"][3].update(role="tool", name="write", content=receipt(7, True))
    assert [n["code"] for n in review_reasons(report, data=data)] == ["later_failure", "possible_recovery"]
    data["messages"][3].update(name="notify", content=receipt(8, True))
    assert review_issue(report, data=data) is None


def test_the_receipt_for_the_current_call_is_not_an_independent_incident():
    data, report = current()
    primary(data, report, '{"tool_calls":[{"id":"refund"}]}')
    event = data["messages"][2]
    event.update(role="tool", content='{"success":false,"tool_call_id":"refund"}')
    assert review_issue(report, data=data) is None
    event.update(content='{"success":false,"tool_call_id":"notify"}')
    assert review_issue(report, data=data) == "later_failure"


def test_pasted_errors_successful_responses_and_another_request_do_not_imply_risk():
    data, report = current()
    primary(data, report, "call the API")
    data["messages"][2].update(role="user", content="error: timeout")
    data["messages"][3].update(role="tool", content='{"success":true,"example":{"success":false}}')
    assert review_issue(report, data=data) is None
    primary(data, report, receipt("order-1", False), "tool", "update")
    data["messages"][3].update(name="update", content=receipt("order-2", True))
    assert review_issue(report, data=data) is None
    data["messages"][3].update(content=receipt("order-1", True))
    assert review_issue(report, data=data) == "possible_recovery"


@pytest.mark.parametrize("claim,expected", [
    ("步骤 #2 已恢复。", True), ("Step 2 fixed this issue.", True),
    ("步骤 2 未修复该问题。", False), ("Step 2 could have fixed this issue.", False),
    ("建议在步骤 2 重试。", False), ("步骤 3 已恢复。", False),
])
def test_recovery_in_explanation_requires_a_later_matching_quote(claim, expected):
    data, report = current()
    report["synthesis"]["diagnosis"]["root_cause"] = "首次请求被拒绝。" + claim
    proof = citation(2, data["messages"][2]["content"], "context")
    report["synthesis"]["evidence"].append(proof)
    assert review_issue(report, data=data) == ("possible_recovery" if expected else None)
    proof["start"] = 9
    assert review_issue(report, data=data) is None


def test_single_without_selection_metadata_and_reset_use_the_snapshot(workspace):
    client, store = workspace
    data, report = current()
    tid = store.add_trace(pipeline_trace())["id"]
    task = client.post("/api/tasks", json={"name": "核对", "trace_ids": [tid], "start": True}).json()
    url = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
    jid = store.run_rows(task["run_id"])[0]["job_id"]
    job = "/api/jobs/" + jid
    for key in ("comparison", "synthesis", "root_selection", "engine_runs"):
        report.pop(key)
    store.update(jid, status="completed", result=report)
    assert client.get(url + "/traces?review=waived").json()["total"] == 1
    report["input_snapshot"] = {"messages": data["messages"]}
    data["messages"][1]["role"] = "user"
    store.update(jid, result=report)
    row, = client.get(url + "/traces?review=pending").json()["items"]
    assert "原文" in row["review_reason"]
    assert client.get(job).json()["review_reasons"][0]["code"] == "missing_quote"
    assert client.get("/api/trace-library").json()["items"][0]["review_status"] is None
    assert "建议复核" in client.get(job + "/export?format=md").text
    for decision, expected in [("confirmed", "confirmed"), ("reset", None)]:
        assert client.post(url+"/reviews", json={"decision": decision, "trace_ids": [tid]}).is_success
        details = client.get(job).json()
        assert details["review_status"] == expected
        assert bool(details["review_reasons"]) == (expected is None)
        markdown = client.get(job + "/export?format=md").text
        assert ("原诊断的归因核验提示" in markdown) == (expected is None)


def test_audit_distinguishes_correct_location_from_strict_pass_and_wrong_explanation():
    from tracelens.evaluation.review_audit import compare, predict

    data, report = current()
    for run in report["engine_runs"].values():
        (run.get("report") or report)["root_selection"]["changed"] = True
    good = predict(report, data)
    rows = {"a": good, "b": good, "c": good, "d": predict(None, data)}
    labels = {key: dict(gold=2 if key == "c" else 1, kind="text") for key in rows}
    result = compare(rows, labels, {"a": "A111", "b": "W101", "c": "A111", "d": ""})
    assert result["failed"] == 1 and result["added_correct"] == 2 and result["added_wrong"] == 1
    assert result["baseline_correct_in_review"] == 2 and result["baseline_strict_in_review"] == 1
    assert result["candidate_correct_in_review"] == result["candidate_strict_in_review"] == 0
    assert result["candidate_unsupported_recommended"] == result["candidate_wrong_reason_recommended"] == 1
