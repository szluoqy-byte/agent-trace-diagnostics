"""A waiver is a decision on the selected diagnosis, never a change to engine output."""

import pytest

from test_quality import report as quality_report, workspace
from test_trajdebug import pipeline_trace
from tracelens.diagnosis.attribution_check import check_attribution
from tracelens.diagnosis.modes import MODE_ENGINES
from tracelens.diagnosis.review_policy import job_review_status, review_issue, review_reasons
from tracelens.diagnosis.synthesis import project_synthesis
from tracelens.trajectories.models import AgentIdentity


def diagnosis(levels="HHL", steps=(1, 2, 3), *, recommended=None, missing=()):
    trace = pipeline_trace()
    names = MODE_ENGINES["standard" if len(levels) == 2 else "deep"]
    reports, assessments = {}, {}
    for name, level, step in zip(names, levels, steps, strict=True):
        quote = trace.messages[step].content[-15:]
        reports[name] = {
            "attribution": {"critical_step": step, "summary": name, "category": name, "reasoning": "未核对授权"},
            "evidence": [] if name in missing else [
                {"step": step, "quote": quote, "source_kind": "original", "original_matched": True, "matched": True}],
        }
        assessments[name] = {"support": {"H": "high", "M": "medium", "L": "low"}[level]}
    same = len(set(steps)) == 1
    state = ("same_step" if missing else "aligned") if same else "different"
    report = {
        **reports[names[0]], "schema_version": 2, "algorithm": "TrajDebug", "mode": "live",
        "comparison": {"state": state, "primary": names[0], "engines": list(names)},
        "engine_runs": {name: {"status": "completed", **({"report": reports[name]} if i else {})}
                        for i, name in enumerate(names)},
        "synthesis": {"status": "completed", "summary": "未确认授权就退款", "assessments": assessments},
    }
    if recommended is not None:
        report["synthesis"]["model_recommendation"] = {"step": recommended, "reason": "原文支持"}
    report = project_synthesis(report)
    step = report["synthesis"]["critical_step"]
    ref = {"step": step, "quote": trace.messages[step].content[-12:], "original_matched": True, "role": "candidate"}
    report["synthesis"].update(evidence=[ref], diagnosis={
        "root_cause": "未确认授权就退款", "causal_chain": [{"event": "执行退款", "evidence": ref}]})
    report["attribution_check"] = check_attribution(trace, report)
    return report


@pytest.mark.parametrize("levels,steps,issue", [
    ("HHL", (1, 2, 3), None), ("LHH", (1, 2, 3), None), ("HLH", (1, 2, 1), None),
    ("HML", (1, 2, 3), None), ("LLH", (1, 1, 3), None), ("MH", (1, 3), None),
    ("MLL", (1, 2, 3), "no_high_support"), ("MM", (1, 3), "no_high_support"),
    ("HH", (1, 2), "conflicting_support"), ("HHM", (1, 2, 3), "conflicting_support"),
    ("HHH", (1, 2, 3), "conflicting_support"), ("HHM", (1, 1, 3), None),
])
def test_support_for_disagreeing_steps(levels, steps, issue):
    report = diagnosis(levels, steps)
    messages = pipeline_trace().model_dump()["messages"]
    assert review_issue(report, messages=messages) == issue
    reasons = review_reasons(report, messages=messages)
    assert (reasons[0]["code"] if reasons else None) == issue


def test_agreement_needs_two_citing_engines_even_if_all_picked_the_same_step():
    two = diagnosis(steps=(1, 1, 1), missing=("trajdebug",))
    assert two["comparison"]["state"] == "same_step"
    assert not review_reasons(two) and review_issue(two) is None
    one = diagnosis(steps=(1, 1, 1), missing=("trajdebug", "chief"))
    assert review_issue(one) == "incomplete_evidence"
    one["comparison"].pop("engines")
    one["engine_runs"]["chief"]["report"]["evidence"] = one["synthesis"]["evidence"]
    assert review_issue(one) == "incomplete_evidence"  # Historical CHIEF was reference-only.


@pytest.mark.parametrize("code", ["later_failure", "possible_recovery", "missing_step"])
def test_attribution_warnings_still_require_review(code):
    for report in (diagnosis(), diagnosis(steps=(1, 1, 1), missing=("trajdebug",))):
        report["attribution_check"]["notes"].append({"code": code, "steps": [1], "message": code})
        assert review_issue(report) == code


def test_waiver_requires_selected_engine_and_root_cause_to_cite_the_selected_step():
    assert review_issue(diagnosis(recommended=2, missing=("agentdebugx",))) == "missing_engine_evidence"
    report = diagnosis()
    report["evidence"][0]["source_kind"] = "compressed"
    assert review_issue(report) == "missing_engine_evidence"
    report = diagnosis()
    report["synthesis"]["diagnosis"]["causal_chain"][0]["evidence"]["step"] = 3
    assert review_issue(report) == "missing_root"
    report = diagnosis()
    report["synthesis"]["diagnosis"].pop("root_cause")
    assert review_issue(report) == "missing_root"
    report["synthesis"]["status"] = "failed"
    assert review_issue(report) == "incomplete_synthesis"
    report = diagnosis()
    report["engine_runs"]["chief"]["status"] = "failed"
    assert review_issue(report) == "incomplete"
    assert job_review_status({"status": "completed", "result": {"attribution": {"critical_step": 1}}}, []) is None


@pytest.mark.parametrize("same", [False, True])
def test_waiver_in_lists_details_exports_discovery_and_review_reset(workspace, same):
    client, store = workspace
    trace = pipeline_trace()
    trace.agent_identity = AgentIdentity(key="agent", name="退款助手", span_id="root", field="name")
    tid = store.add_trace(trace)["id"]
    task = client.post("/api/tasks", json={"name": "异常退款", "diagnosis_mode": "deep",
                                           "trace_ids": [tid], "start": True}).json()
    scope = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
    jid = store.run_rows(task["run_id"])[0]["job_id"]
    job = "/api/jobs/" + jid
    raw = diagnosis(steps=(1, 1, 1), missing=("trajdebug",)) if same else diagnosis(recommended=2)
    step = 1 if same else 2
    store.update(jid, status="completed", result=raw)
    page = client.get(scope + "/traces?review=waived").json()
    assert page["counts"]["review_waived"] == 1 and page["counts"]["review_pending"] == 0
    row, = page["items"]
    assert row["critical_step"] == step and "review_reason" not in row
    detail = client.get(job).json()
    assert detail["review_status"] == "waived" and not detail["review_reasons"]
    assert detail["result"]["synthesis"]["critical_step"] == step
    assert client.get(job + "/export").json()["job"]["review_status"] == "waived"
    md = client.get(job + "/export?format=md").text
    assert "结论状态：推荐采用" in md and "暂定关键步骤" not in md and "归因核验提示" not in md
    release = {"agent": store.agent_catalog()[0]["key"], "agent_version": ""}
    preview = client.post("/api/discovery-tasks/preview", json=release).json()
    record, = preview["records"]
    assert record["source"] == ("ai_agreed" if same else "ai") and not record.get("review_reasons")
    assert not quality_report(client)["current"]["rows"][0]["notes"]
    for decision, expected in (("rejected", "rejected"), ("reset", "waived")):
        change = client.post(scope + "/reviews", json={"trace_ids": [tid], "decision": decision})
        assert change.json()["updated"] == 1
        assert client.get(job).json()["review_status"] == expected
        assert store.run_rows(task["run_id"])[0]["review_status"] == expected
    assert store.job(jid)["result"] == raw
    raw["input_snapshot"] = {"messages": trace.model_dump()["messages"]}
    raw["input_snapshot"]["messages"][step]["content"] = "分析时的原文与当前轨迹不同"
    store.update(jid, result=raw)
    assert client.get(job).json()["review_status"] is None
    assert client.get(scope + "/traces?review=pending").json()["total"] == 1
    assert client.get(job + "/export").json()["job"]["review_status"] is None
