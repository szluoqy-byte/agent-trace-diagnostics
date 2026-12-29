"""Single-step explanations and independently verified changes in live synthesis."""

import json

import pytest

from test_chronology import answer, exception
from test_synthesis import COMPARISON, engine_reports
from test_trajdebug import pipeline_trace, provider
from tracelens.config import Settings
from tracelens.diagnosis.focus import earlier_origins
from tracelens.diagnosis.reporting import markdown_report
from tracelens.diagnosis.review_policy import review_issue
from tracelens.diagnosis.synthesis import project_synthesis, synthesize
from tracelens.workflows.discovery.scope import collect_case


async def run(tmp_path, provider, replies, reports=None, language="zh"):
    url, _, state = provider
    reports = reports or engine_reports()
    queue = iter(replies)
    received = []

    def reply(prompt, message):
        received.append(message)  # The fixture logs only successes after the HTTP status check.
        item = next(queue, {})
        return item(json.loads(message)) if callable(item) else item

    state["extra_request_reply"] = reply
    cfg = Settings(data_dir=tmp_path, base_url=url, model="fixture", prompt_language=language)
    s = await synthesize(pipeline_trace(), reports, dict.fromkeys(reports, []), cfg, COMPARISON, focus_first=True)
    assert s["status"] == "completed" and s["calls"] == s["requests"] == len(received) <= 2
    report = {**reports["agentdebugx"], "comparison": COMPARISON, "synthesis": s,
              "engine_runs": {k: {"status": "completed", "report": r} for k, r in reports.items()}}
    assert project_synthesis(report, step_count=4)["synthesis"] == s
    return report


def proposal(**proof):
    data = answer([exception(**proof)])
    data["causes"]["1"] = None
    return data


def confirmation(step, *ids):
    return {"symptom": "状态错误", "causes": {str(step): {
        "root_cause": "核验后的原因", "causal_chain": [{"evidence_id": key, "event": "核验事实"} for key in ids]}}}


@pytest.mark.parametrize("proof", [{}, {"proof_id": "E2"}, {"proof_id": "E4"}, {"proof_id": "unseen"}])
async def test_missing_or_circular_proof_does_not_reopen(tmp_path, provider, proof):
    s = (await run(tmp_path, provider, [proposal(**proof)]))["synthesis"]
    assert s["calls"] == 1 and s["critical_step"] == 1
    assert "verification" not in s and "root_cause" not in s["diagnosis"]


@pytest.mark.parametrize("language", ["en", "zh"])
async def test_verified_exception_needs_two_distinct_events(tmp_path, provider, language):
    reply = proposal(proof_id="E3")
    report = await run(tmp_path, provider, [reply, confirmation(3, "E3", "E4")], language=language)
    s = report["synthesis"]
    assert (s["focus_step"], s["critical_step"], s["calls"]) == (1, 3, 2)
    assert s["verification"]["status"] == "accepted" and s["summary"] == "核验后的原因"
    assert s["chronology"]["exceptions"][0]["proof_step"] == 2
    assert "核验步骤 #2" in markdown_report({"title": "test"}, {"result": report}, [])
    body = json.loads(provider[1][1]["request"]["messages"][1]["content"])
    assert body["required_proof_ids"] == ["E3"] and "conclusions" not in body and body["focus_step"] == 3


@pytest.mark.parametrize("replies, status", [
    ([proposal(proof_id="E3"), {}], "failed"),
    ([proposal(proof_id="E3"), confirmation(3, "E2", "E4")], "unconfirmed"),
    ([proposal(proof_id="E3"), confirmation(3, "E3")], "unconfirmed"),
    ([{}, proposal(proof_id="E3")], "budget_exhausted"),
])
async def test_unverified_alternative_cannot_replace_focus(tmp_path, provider, replies, status):
    s = (await run(tmp_path, provider, replies))["synthesis"]
    assert s["verification"]["status"] == status and s["critical_step"] == 1
    assert s["chronology"]["exceptions"] == [] and "root_cause" not in s["diagnosis"]


async def test_optional_model_failure_keeps_the_first_result(tmp_path, provider):
    def fail_verify(payload):
        provider[2]["agentdebugx_error_status"] = 401
        return {}

    report = await run(tmp_path, provider, [proposal(proof_id="E3"), fail_verify])
    s = report["synthesis"]
    assert s["critical_step"] == 1 and s["verification"]["failure"] == "request_failed"
    assert "补充核验未完成" in markdown_report({"title": "test"}, {"result": report}, [])


async def test_distinct_completion_cannot_borrow_an_unrequested_explanation(tmp_path, provider):
    data = answer([exception(proof_id="E3")])
    s = (await run(tmp_path, provider, [data]))["synthesis"]
    assert s["calls"] == 1 and "verification" not in s
    assert s["critical_step"] == 1 and s["summary"] == data["causes"]["1"]["root_cause"]


def upstream_reports():
    reports = engine_reports()
    reports["agentdebugx"]["attribution"]["critical_step"] = 2
    reports["agentdebugx"]["official_output"] = {"findings": [{"event_id": "step-1"}] * 2}
    reports["chief"]["official_output"] = {"candidates": {"candidate_error_steps": [{"step_id": 1}]}}
    return reports


def test_two_distinct_engines_and_judgable_action_required():
    reports = upstream_reports()
    t = pipeline_trace()
    assert not earlier_origins(t, {"agentdebugx": reports["agentdebugx"]}, 2, {})
    t.messages[1].judgable = False
    assert not earlier_origins(t, reports, 2, {})
    t.messages[1].judgable = True
    assert not earlier_origins(t, reports, 1, {})
    reports["trajdebug"] = {"triggers": [{"step": 1}, {"step": 0}]}
    assert len(earlier_origins(t, reports, 2, {})) == 1


@pytest.mark.parametrize("linked", [True, False])
async def test_upstream_step_requires_binding_and_manual_review(tmp_path, provider, linked):
    reports = upstream_reports()

    def first(payload):
        origin, = payload["earlier_origins"]
        assert origin["step"] == 1 and origin["engines"] == ["agentdebugx", "chief"]
        data = answer([])
        data["causes"] = {"2": None}
        data["recommendation"].update(step=1, evidence_ids=[origin["evidence_id"]])
        return data

    def verify(payload):
        key, = [key for key, ref in payload["evidence"].items()
                if ref["step"] == 1 and ref["role"] == "candidate"]
        return confirmation(1, key, "E1" if linked else "unknown")

    report = await run(tmp_path, provider, [first, verify], reports)
    s = report["synthesis"]
    if not linked:
        assert s["critical_step"] == 2 and s["verification"]["status"] == "unconfirmed"
        return
    assert s["critical_step"] == 1 and s["preferred_engine"] is None
    assert review_issue(report) == "supplemental_origin"
    assert "原最早候选为 #2" in markdown_report({"title": "test"}, {"result": report}, [])
    data = {**pipeline_trace().model_dump(), "agent_identity": "demo"}
    state, case = collect_case(data, {"schema_version": 2, **report}, {}, include_path=True)
    assert state == "included" and case["source"] == "ai_unsettled"
    assert case["step"] == 1 and case["quote"] == data["messages"][1]["content"]
    assert "#1" in case["diagnosis_path"] and "#2" in case["diagnosis_path"]
    report["attribution"]["critical_step"] = 0
    stale = project_synthesis(report, step_count=4)["synthesis"]
    assert stale["critical_step"] == 0 and "diagnosis" not in stale and "origin" not in stale["chronology"]
