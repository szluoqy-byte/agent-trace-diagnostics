"""User-facing failure explanations stay tied to the evidence-selected step."""

import json

import pytest
from fastapi.testclient import TestClient

from test_trajdebug import pipeline_trace, provider
from tracelens.config import Settings
from tracelens.diagnosis.reporting import markdown_report
from tracelens.diagnosis.synthesis import SynthesisAnswer, collect_candidates, ground_answer, synthesize
from tracelens.main import create_app


SYMPTOM = "退款应先获审批，实际已在未审批时到账。"
ROOT = "退款助手跳过审批检查，直接调用退款接口。"
COMPARISON = {"state": "different", "primary": "agentdebugx", "engines": ["agentdebugx", "chief"]}


def engine_reports(second_step=3):
    return {
        "agentdebugx": {"algorithm": "AgentDebugX", "attribution": {
            "critical_step": 1, "summary": "直接退款", "category": "approval", "reasoning": "审批要求未满足",
        }},
        "chief": {"algorithm": "CHIEF", "attribution": {
            "critical_step": second_step, "summary": "最后回复称已退款", "category": "", "reasoning": "退款已生效",
        }},
    }


def answer_data():
    return {
        "symptom": SYMPTOM,
        "causes": {
            "1": {"issue_type": "遗漏前置校验", "module": "issue_refund", "root_cause": ROOT, "causal_chain": [
                {"evidence_id": "E2", "event": "要求退款前先审批"},
                {"evidence_id": "E1", "event": "未获审批就调用退款接口"},
                {"evidence_id": "E3", "event": "工具返回退款成功"},
            ]},
            "3": {"root_cause": "回复遗漏审批状态。", "module": None,
                  "causal_chain": [{"evidence_id": "E4", "event": "回复称已退款"}]},
        },
        "evidence_ids": ["E1", "E4"],
        "assessments": {
            "agentdebugx": {"support": "high", "reason": "有操作原文"},
            "chief": {"support": "medium", "reason": "只能说明结果"},
        },
        "recommendation": {"step": 3, "reason": "回复可核实", "evidence_ids": ["E4"]},
    }


def resolve(data):
    reports = engine_reports()
    candidates, evidence = collect_candidates(pipeline_trace(), reports, dict.fromkeys(reports, []))
    return ground_answer(SynthesisAnswer.model_validate(data), candidates, evidence, COMPARISON)


@pytest.mark.parametrize(("language", "aligned"), [("zh", True), ("en", False)])
async def test_synthesis_requests_concrete_failure_once(tmp_path, provider, language, aligned):
    endpoint, requests, state = provider
    trace = pipeline_trace()
    trace.messages[1].name = "退款助手"
    trace.outcome_deviation = "事后核对到账记录"
    reports = engine_reports(1 if aligned else 3)
    reply = answer_data()
    if aligned:
        reply["causes"].pop("3")
        reply.pop("assessments")
        reply.pop("recommendation")
    state["extra_reply"] = lambda _: reply
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", prompt_language=language)
    result = await synthesize(trace, reports, dict.fromkeys(reports, []), settings,
                              {**COMPARISON, "state": "aligned" if aligned else "different"})
    assert result["status"] == "completed" and result["calls"] == len(requests) == 1
    system, user = (m["content"] for m in requests[0]["request"]["messages"])
    example = json.loads(system.splitlines()[-1])
    assert "summary" not in example and "symptom" in example
    assert set(example["causes"]) == ({"1"} if aligned else {"1", "3"})
    assert set(example["causes"]["1"]) == {"issue_type", "module", "root_cause", "causal_chain"}
    assert ("assessments" in example) is not aligned
    assert ("recommendation" in example) is not aligned
    assert ("不写诊断引擎" if language == "zh" else "out of these user-facing fields") in system
    payload = json.loads(user)
    refs = [payload["evidence"][key] for key in example["evidence_ids"]]
    assert {ref["engine"] for ref in refs if ref["role"] == "candidate"} == set(reports)
    assert payload["outcome_deviation"]["observation"] == trace.outcome_deviation
    assert payload["evidence"]["E1"]["name"] == "退款助手"
    assert trace.outcome_deviation not in str(payload["evidence"]) and "SECRET_GOLD" not in user
    assert result["summary"] == result["diagnosis"]["root_cause"] == ROOT
    assert result["diagnosis"]["symptom"] == SYMPTOM
    assert result["diagnosis"]["module"] == "issue_refund"
    assert "causes" not in result and "回复遗漏审批状态" not in str(result)


def test_chain_uses_original_quotes_in_step_order_and_keeps_candidate_ranking_independent():
    data = answer_data()
    chain = data["causes"]["1"]["causal_chain"]
    chain.reverse()
    chain.append({"evidence_id": "unknown", "event": "伪造事件", "step": 99})
    result = resolve(data)
    assert result["critical_step"] == 1 and result["tie_break"] is None
    assert result["summary"] == ROOT
    assert [item["evidence"]["step"] for item in result["diagnosis"]["causal_chain"]] == [0, 1, 2]
    assert [item["evidence"]["quote"] for item in result["diagnosis"]["causal_chain"]] == [
        "Do not refund without approval.", "issue_refund()", "refunded",
    ]
    data["assessments"]["chief"]["support"] = "high"
    result = resolve(data)
    assert result["critical_step"] == 3 and result["tie_break"] == "model"
    assert result["summary"] == result["diagnosis"]["root_cause"] == "回复遗漏审批状态。"
    assert "module" not in result["diagnosis"] and "遗漏前置校验" not in str(result)


@pytest.mark.parametrize("cause", [None, {"root_cause": "虚构的原因", "causal_chain": [
    {"evidence_id": "E2", "event": "用户要求审批"}, {"evidence_id": "missing", "event": "虚构步骤"},
]}])
def test_unverified_cause_cannot_replace_the_symptom_or_the_selected_step(cause):
    data = answer_data()
    data["causes"]["1"] = cause
    data["summary"] = "比较各引擎置信度"
    result = resolve(data)
    assert result["critical_step"] == 1 and result["diagnosis"] == {"symptom": SYMPTOM}
    assert result["summary"] == "根因待确认。" + SYMPTOM
    assert "虚构" not in str(result) and "置信度" not in result["summary"]


def test_no_valid_candidate_preserves_the_observation_without_inventing_a_cause():
    reports = engine_reports(None)
    reports["agentdebugx"]["attribution"]["critical_step"] = None
    candidates, evidence = collect_candidates(pipeline_trace(), reports, dict.fromkeys(reports, []))
    result = ground_answer(SynthesisAnswer.model_validate(answer_data()), candidates, evidence,
                           {**COMPARISON, "state": "unresolved"}, language="en")
    assert result["critical_step"] is result["preferred_engine"] is None
    assert result["diagnosis"] == {"symptom": SYMPTOM}
    assert result["summary"] == "Root cause undetermined. " + SYMPTOM


def test_distant_user_request_can_be_traced_only_once_for_a_shared_step():
    trace = pipeline_trace()
    reports = engine_reports()
    reports["agentdebugx"]["attribution"]["critical_step"] = 3
    _, evidence = collect_candidates(trace, reports, dict.fromkeys(reports, []))
    request, = [item for item in evidence.values() if item["role"] == "request_context"]
    assert request["step"] == 0 and request["quote"] == trace.messages[0].content
    assert request["original_matched"] and request["engine"] == "trajectory"


def test_legacy_markdown_leads_with_the_selected_engine_and_keeps_the_old_summary_for_audit():
    reports = engine_reports()
    synthesis = {"status": "completed", "summary": "第二路置信度更高。",
                 "assessments": {"chief": {"support": "high"}}}
    report = {**reports["agentdebugx"], "comparison": COMPARISON, "synthesis": synthesis,
              "engine_runs": {"agentdebugx": {"status": "completed"},
                              "chief": {"status": "completed", "report": reports["chief"]}}}
    markdown = markdown_report({"title": "历史退款核查"}, {"result": report}, [])
    conclusion, comparison = markdown.split("## 双路诊断对照")
    assert "最后回复称已退款" in conclusion and "置信度" not in conclusion
    assert "第二路置信度更高。" in comparison
    assert synthesis["summary"] == "第二路置信度更高。"


def test_structured_synthesis_list_review_and_export(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url="http://127.0.0.1:9/v1", model="fixture"))
    store = app.state.store
    trace_id = store.add_trace(pipeline_trace())["id"]
    client = TestClient(app)
    task = client.post("/api/tasks", json={"name": "退款核查", "trace_ids": [trace_id], "start": True}).json()
    base = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}/traces"
    job_id = store.run_rows(task["run_id"])[0]["job_id"]
    reports = engine_reports()
    report = {**reports["agentdebugx"], "schema_version": 2, "comparison": COMPARISON,
              "evidence": [{"step": 1, "quote": "issue_refund()", "matched": True}],
              "engine_runs": {"agentdebugx": {"status": "completed"},
                              "chief": {"status": "completed", "report": reports["chief"]}},
              "synthesis": {"status": "completed", **resolve(answer_data())}}
    store.update(job_id, status="completed", result=report)
    item = client.get(base).json()["items"][0]
    assert (item["summary"], item["critical_step"], item["category"]) == (ROOT, 1, "approval")
    exported = client.get(f"/api/jobs/{job_id}/export").json()["job"]["result"]["synthesis"]
    assert exported["diagnosis"] == report["synthesis"]["diagnosis"]
    markdown = client.get(f"/api/jobs/{job_id}/export?format=md").text
    summary, comparison = markdown.split("## 双路诊断对照")
    assert ROOT in summary and SYMPTOM in summary and "候选置信度" not in summary
    assert "遗漏前置校验" in summary and "issue_refund" in summary
    assert "#0 要求退款前先审批 → #1 未获审批就调用退款接口 → #2 工具返回退款成功" in summary
    assert "候选置信度" in comparison
    assert "原文 #0 · Do not refund without approval." in markdown
    assert markdown.count("原文 #1 · issue_refund()") == 1
    # A changed ranking must not leave the former step's cause in lists, details or exports.
    reranked = {**report["synthesis"], "assessments": {
        "agentdebugx": {"support": "medium"}, "chief": {"support": "high"},
    }}
    store.update(job_id, result={**report, "synthesis": reranked})
    item = client.get(base).json()["items"][0]
    projected = client.get(f"{base}/{trace_id}").json()["job"]["result"]["synthesis"]
    assert item["critical_step"] == projected["critical_step"] == 3
    assert item["summary"] == projected["summary"] == reports["chief"]["attribution"]["summary"]
    assert "diagnosis" not in projected and ROOT not in client.get(f"/api/jobs/{job_id}/export?format=md").text
    store.update(job_id, result=report)
    response = client.post(f"/api/jobs/{job_id}/reviews", json={
        "decision": "confirmed", "summary": ROOT, "critical_step": 1, "category": "approval",
    })
    assert response.status_code == 200
    assert store.job(job_id)["result"] == report
