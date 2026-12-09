import asyncio
import json
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from test_diagnosis_engines import dual_answer
from test_trajdebug import pipeline_trace, provider
from tracelens._vendor.chief.pipeline import parse_subtasks
from tracelens.config import Settings
from tracelens.diagnosis.engines.chief.runner import (
    diagnose_chief, present_chief, run_pipeline, to_chief, valid_partition,
)
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.input import to_unified
from tracelens.diagnosis.orchestrator import diagnose_trace
from tracelens.model_runtime.errors import ModelError
from tracelens.main import create_app
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.trajectories.ingest import parse_upload


def chief_answer(system, user, *, step=1, quote="issue_refund()"):
    if not system.startswith(("Analyze the supplied run", "分析提供的执行轨迹")):
        return dual_answer(system, user)
    chinese = system.startswith("分析")
    if "Evidence Quote JSON:" in user:
        reason = "退款缺少授权。" if chinese else "The refund lacked approval."
        return f'Agent Name: agent\nStep Number: {step}\nReason for Mistake: {reason}\nEvidence Quote JSON: {json.dumps(quote)}'
    if "Candidate Error Steps:" in user:
        return (f"Candidate Error Subtasks: [S1]\nCandidate Error Agents: [agent]\n"
                f"Candidate Error Steps:\n- step_id: {step}\n  agent_in_step: [agent]\n"
                "  data_issue:\n    source_step: 1\n    explanation: Approval was missing.\n  confidence: 0.75")
    name = "处理退款" if chinese else "Handle refund"
    if "Agents_edges:" in user:
        return f"The Subtask Name: {name}\nAgents_edges: []"
    if "-- Observation:" in user:
        return (f"The Subtask Name: {name}\nAgents:\n- Agent: agent\n  -- Action: Request refund\n"
                "  -- Observation: Approval missing\n  -- Thought: Proceed\n  -- Result: Refund\nData_Flow: []")
    if "Data_Transfer:" in user:
        return "[]"
    return f"The Subtask Name: {name}\nStep Range: 0-3\nThe Oracle: Check approval\nEvidence: Request and result"


@pytest.mark.parametrize("language, label", [
    ("zh", "事后验收上下文（执行结束后填写）"),
    ("en", "Post-run acceptance context (recorded after execution)"),
])
async def test_deep_uses_acceptance_context_without_changing_execution_inputs(tmp_path, provider, language, label):
    endpoint, requests, state = provider
    state.update(extra_request_reply=chief_answer, critical_step=1)
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", prompt_language=language, max_retries=0)
    trace = pipeline_trace()
    original_inputs = (to_unified(trace), to_chief(trace), to_agentdebugx(trace))
    trace.outcome_deviation = "验收发现：退款无审批依据。" + ("补充说明" * 60) + " END_OF_REVIEW"
    assert original_inputs == (to_unified(trace), to_chief(trace), to_agentdebugx(trace))

    async def progress(*_):
        pass

    first = await diagnose_trace(trace, settings, progress, mode="deep")
    assert first["outcome_deviation"] == trace.outcome_deviation
    assert {name: run["status"] for name, run in first["engine_runs"].items()} == {
        "agentdebugx": "completed", "chief": "completed", "trajdebug": "completed",
    }
    forwarded = []
    for call in requests:
        messages = call["request"]["messages"]
        system, user = messages[0]["content"], messages[-1]["content"]
        if "END_OF_REVIEW" in user:
            assert label in user and trace.outcome_deviation in user
            assert call["stage"] not in {"compression", "clustering", "state"}
            forwarded.append((call["stage"], system, user))
    assert {"detection", "attribution"} <= {stage for stage, *_ in forwarded}
    assert sum(system.startswith(("Analyze the supplied run", "分析提供的执行轨迹")) for _, system, _ in forwarded) == 6
    assert any("mode=post_run_acceptance" in user for _, _, user in forwarded)

    requests.clear()
    trace.outcome_deviation = "更新了退款验收记录。"
    second = await diagnose_trace(trace, settings, progress, mode="deep")
    assert second["outcome_deviation"] == trace.outcome_deviation
    assert len(requests) >= len(forwarded)
    assert any(trace.outcome_deviation in msg["content"] for call in requests for msg in call["request"]["messages"])


def test_chief_accepts_equivalent_step_ranges_without_shifting_optional_fields():
    subtasks = parse_subtasks(
        "**The Subtask Name:** Check authorization\n**Step Range:** `step0 – step1`\nThe Oracle: Approved\n"
        "2. **The Subtask Name:** Call refund API\nStep Range：#2\nEvidence: Tool request\n"
        "The Subtask Name: Read result\nStep Range: 3-3\nThe Oracle: Verify outcome\nEvidence: Tool result"
    )
    assert valid_partition(subtasks, 4)
    assert [task["step_range"] for task in subtasks] == ["0-1", "2-2", "3-3"]
    assert [task["oracle"] for task in subtasks] == ["Approved", "", "Verify outcome"]
    assert [task["evidence"] for task in subtasks] == ["", "Tool request", "Tool result"]


@pytest.mark.parametrize("invalid_range", ["0-1", "1-4", "0-1, 3-3"])
async def test_chief_stops_after_one_subtask_retry_when_coverage_still_fails(invalid_range):
    calls = []

    async def call_model(stage, prompt):
        calls.append((stage, prompt))
        return f"The Subtask Name: First task\nStep Range: {invalid_range}\nThe Oracle: Check the result"

    with pytest.raises(ModelError, match="两次任务分解.*#0 至 #3"):
        await run_pipeline(to_chief(pipeline_trace()), "zh", call_model)

    assert [stage for stage, _ in calls] == [1, 1]
    assert "上一次的子任务范围未通过校验" in calls[1][1]


@pytest.mark.parametrize("filename", ["deepagent-template.json", "otel-genai-template.json"])
def test_chief_adapter_uses_the_canonical_order_for_supported_uploads(filename):
    template = Path(__file__).parents[2] / "frontend" / "public" / "templates" / filename
    trace, *_ = parse_upload(template.read_bytes(), filename, workbench=True)
    if trace.outcome == "unknown":
        trace.outcome = "failed"
    history = to_chief(trace)["history"]
    assert [event["step"] for event in history] == [f"step{message.step}" for message in trace.messages]
    assert [event["content"] for event in history] == [message.content for message in trace.messages]
    if trace.deepagent:
        by_span = {message.source_step.rpartition(":")[0]: message.step for message in trace.messages}
        spans = {span["span_id"]: span for span in trace.deepagent.spans}
        for message, event in zip(trace.messages, history, strict=True):
            span_id = message.source_step.rpartition(":")[0]
            if span_id in spans:
                assert event.get("parent_step") == by_span.get(spans[span_id].get("parent_id"))


async def test_chief_waits_for_the_shared_model_slot(tmp_path, provider):
    endpoint, requests, state = provider
    state["extra_request_reply"] = chief_answer
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", llm_concurrency=1, max_retries=0)
    ready = asyncio.Event()

    async def progress(*_):
        ready.set()

    with ModelSlots.for_settings(settings).request():
        run = asyncio.create_task(diagnose_chief(pipeline_trace(), settings, progress))
        await asyncio.wait_for(ready.wait(), 2)
        await asyncio.sleep(0.1)
        assert not requests
    assert (await asyncio.wait_for(run, 5))["usage"]["requests"] == 6


@pytest.mark.parametrize("language", ["zh", "en"])
async def test_chief_uses_six_localized_stages_and_verified_quotes(tmp_path, provider, language):
    endpoint, requests, state = provider
    state["extra_request_reply"] = chief_answer
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", prompt_language=language,
                        api_key="default-key", headers={"authorization": "Bearer custom-key", "X-Tenant": "chief"},
                        request_parameters={"temperature": 0.2, "reasoning_effort": "low"},
                        max_tokens=2048, max_retries=0)
    events = []

    async def progress(*args):
        events.append(args)

    report = await diagnose_chief(pipeline_trace(), settings, progress)
    assert len(requests) == 6 and report["usage"] == {"requests": 6, "prompt_tokens": 60, "completion_tokens": 30}
    assert all(call["authorization"] == ["Bearer custom-key"] for call in requests)
    assert all(call["headers"]["x-tenant"] == "chief" and call["request"]["max_tokens"] == 2048 for call in requests)
    assert all(call["request"]["temperature"] == 0.2 and call["request"]["reasoning_effort"] == "low" for call in requests)
    assert "SECRET_GOLD" not in str(requests) and report["provenance"]["rag"] is False
    assert all(("任务目标：" in call["request"]["messages"][-1]["content"]) == (language == "zh") for call in requests)
    assert report["attribution"]["critical_step"] == 1 and report["root_cause_agent"] == "agent"
    assert report["evidence"][0]["original_matched"]
    assert report["official_output"]["dag_graph"]["subtasks"][0]["agents"][0]["agent"] == "agent"
    assert report["official_output"]["candidates"]["candidate_error_steps"][0]["step_id"] == 1
    assert events[-1][1] == 100


async def test_chief_reports_empty_or_out_of_range_evidence_and_skips_success(tmp_path, provider):
    endpoint, requests, state = provider
    state["extra_request_reply"] = lambda system, user: chief_answer(system, user, quote="refund complete")
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", max_retries=0)

    async def progress(*_):
        pass

    trace = pipeline_trace()
    report = await diagnose_chief(trace, settings, progress)
    assert report["attribution"]["critical_step"] == 1
    assert report["evidence"][0]["step"] is None and not report["evidence"][0]["original_matched"]
    state["extra_request_reply"] = lambda system, user: chief_answer(system, user, step=40)
    report = await diagnose_chief(trace, settings, progress)
    assert report["attribution"]["critical_step"] is None and not report["evidence"]
    assert report["official_output"]["candidates"]["candidate_error_steps"] == []
    trace.outcome = "succeeded"
    report = await diagnose_chief(trace, settings, progress)
    assert report["usage"]["requests"] == 0 and len(requests) == 12
    assert report["task_outcome"] == "succeeded"
    trace.outcome = "failed"
    state["agentdebugx_error_status"] = 403
    with pytest.raises(ModelError, match="HTTP 403") as error:
        await diagnose_chief(trace, settings, progress)
    assert error.value.usage["requests"] == 1
    assert "private gateway detail" not in str(error.value)


@pytest.mark.parametrize("reported_step, quote, candidates, expected", [
    (None, "issue_refund()", [1], 1),
    (40, "issue_refund()", [1], 1),
    (None, "issue_refund()", [1, 3], None),
    (None, "issue_refund()", [2], None),
    (None, "", [1], None),
])
def test_chief_recovers_step_only_when_final_quote_matches_a_unique_candidate(tmp_path, reported_step, quote, candidates, expected):
    trace = pipeline_trace()
    trace.messages[3].content += " issue_refund()"
    final = {"mistake_step": reported_step, "reason": "Refund lacked approval.", "mistake_agent": "agent", "quote": quote}
    native = {"final": final, "candidates": {"candidate_error_steps": [{"step_id": step} for step in candidates]}}
    report = present_chief(trace, native, Settings(data_dir=tmp_path), "en", {}, 0)
    assert report["attribution"]["critical_step"] == expected
    assert bool(report["evidence"]) is (expected is not None)
    if expected is not None:
        assert report["evidence"][0]["step"] == expected and report["evidence"][0]["original_matched"]
    assert report["official_output"]["final"]["mistake_step"] == reported_step


@pytest.mark.parametrize(("mode", "scenario"), [
    ("chief", "normal"), ("dual_chief", "normal"), ("dual_chief", "invalid_final"), ("dual_chief", "repair_subtasks"),
    ("dual_chief", "aligned"), ("dual_chief", "trajdebug_failed"),
])
def test_chief_task_uses_saved_connection_and_participates_in_synthesis(tmp_path, provider, mode, scenario, monkeypatch):
    endpoint, requests, state = provider
    bad_chief = scenario == "invalid_final"
    subtask_prompts = []
    chief_step = 1 if scenario == "aligned" else 3

    if scenario == "trajdebug_failed":
        async def fail_standard(*_):
            raise ModelError("Fixture engine failure")
        monkeypatch.setattr("tracelens.diagnosis.orchestrator.diagnose_trajdebug", fail_standard)

    def answer(system, user):
        if system.startswith("Produce up to three engineering recommendations"):
            return json.dumps({"suggestions": [{"priority": "high", "problem": "Missing approval",
                "change": "Check approval before refunding", "verification": "Replay an unapproved refund",
                "evidence_ids": ["E1"]}]})
        if bad_chief and "Evidence Quote JSON:" in user:
            return "Unparseable evaluation result."
        if system.startswith("Analyze the supplied run") and "Step Range:" in user:
            subtask_prompts.append(user)
            if scenario == "repair_subtasks" and len(subtask_prompts) == 1:
                return "The Subtask Name: Partial scope\nStep Range: 0-1\nThe Oracle: Check approval"
        return chief_answer(system, user, step=chief_step, quote="issue_refund()" if chief_step == 1 else "refund complete")

    state.update(critical_step=1, extra_request_reply=answer)
    app = create_app(Settings(data_dir=tmp_path))
    trace_id = app.state.store.add_trace(pipeline_trace())["id"]
    with TestClient(app) as client:
        assert client.post("/api/model-configurations", json={
            "name": "Fixture", "base_url": endpoint, "model": "saved-model", "api_key": "fixture-key",
            "headers": {"X-Tenant": "fixture-tenant"}, "make_default": True,
        }).status_code == 201
        assert client.put("/api/runtime-settings", json={"llm_concurrency": 1, "max_retries": 0}).status_code == 200
        created = client.post("/api/tasks", json={
            "name": "CHIEF 根因定位", "trace_ids": [trace_id], "diagnosis_mode": mode,
            "start": True, "prompt_language": "en", "auto_feedback": mode == "chief",
        })
        assert created.status_code == 200, created.text
        task_id, run_id = (created.json()[key] for key in ("task_id", "run_id"))
        route = f"/api/tasks/{task_id}/runs/{run_id}/traces/{trace_id}"
        deadline = monotonic() + 15
        while True:
            job = client.get(route).json()["job"]
            feedback_done = mode != "chief" or (job.get("feedback") or {}).get("status") in {"completed", "failed"}
            if job["status"] == "failed" or (job["status"] == "completed" and feedback_done) or monotonic() >= deadline:
                break
            sleep(0.05)
        assert job["status"] == "completed", job
        native = client.get(f"/api/jobs/{job['id']}/artifacts/chief")
        if bad_chief:
            assert native.status_code == 404
        else:
            assert native.status_code == 200 and native.json()["final"]["mistake_step"] == chief_step
        report = job["result"]
        task = client.get(f"/api/tasks/{task_id}").json()
        config = next(run["config"] for run in task["runs"] if run["id"] == run_id)
        assert config["diagnosis_mode"] == mode
        assert config["chief_prompt_profile"] == "chief-en-v2"
        assert all(call["headers"]["x-tenant"] == "fixture-tenant" and call["request"]["model"] == "saved-model"
                   for call in requests)
        if mode == "chief":
            assert report["algorithm"] == "CHIEF" and job["feedback_eligible"]
            assert job["review_status"] is None and report["evidence"][0]["step"] == 3
            assert job["feedback"]["status"] == "completed"
            assert job["feedback"]["result"]["critical_step"] == chief_step
            assert job["feedback"]["result"]["usage"]["requests"] == 1
        else:
            chief = report["engine_runs"]["chief"]
            if bad_chief:
                assert chief["status"] == "failed" and chief["usage"]["requests"] == 6
            else:
                assert chief["report"]["attribution"]["critical_step"] == chief_step
                if scenario == "repair_subtasks":
                    assert len(subtask_prompts) == 2
                    assert "The previous subtask ranges did not pass validation" in subtask_prompts[1]
                    assert chief["report"]["usage"]["requests"] == 7
                    assert native.json()["dag_graph"]["subtasks"][0]["step_range"] == "0-3"
            engines = {"trajdebug", "agentdebugx", "chief"}
            if bad_chief:
                engines.remove("chief")
            if scenario == "trajdebug_failed":
                engines.remove("trajdebug")
            assert set(report["comparison"]["engines"]) == engines
            synthesis = report["synthesis"]
            assert synthesis["status"] == "completed"
            assert {item["engine"] for item in synthesis["evidence"]} == engines
            assert synthesis["critical_step"] == (1 if bad_chief else chief_step)
            assert job["review_status"] == ("waived" if scenario == "aligned" else None)
            entries = client.get(route.rsplit("/", 1)[0]).json()["items"]
            assert entries[0]["critical_step"] == synthesis["critical_step"]
            assert entries[0]["review_status"] == job["review_status"]
            request = next(call["request"] for call in requests
                           if call["request"]["messages"][0]["content"].startswith("You synthesize"))
            data = json.loads(request["messages"][1]["content"])
            assert set(data["conclusions"]) == engines
            if "chief" in engines:
                assert data["conclusions"]["chief"]["diagnostic_process"]["source_step"] == 1
            if scenario == "aligned":
                assert "assessments" not in synthesis
            else:
                assert set(synthesis["assessments"]) == engines
                assert synthesis["preferred_engine"] == ("agentdebugx" if bad_chief else "chief")
        markdown = client.get(f"/api/jobs/{job['id']}/export?format=md").text
        assert "CHIEF-S" in markdown
        if mode == "dual_chief" and not bad_chief and scenario != "aligned":
            assert "CHIEF-S · #3 · 候选置信度 高" in markdown
        if mode == "dual_chief" and scenario == "normal":
            response = client.post(f"/api/jobs/{job['id']}/reviews", json={
                "decision": "confirmed", "critical_step": 3, "category": "", "summary": synthesis["summary"],
            })
            assert response.status_code == 200, response.text
            confirmed = client.get(route).json()["job"]
            assert confirmed["review_status"] == "confirmed"
            assert confirmed["reviews"][0]["data"]["critical_step"] == 3


@pytest.mark.parametrize(("mode", "expected_mode", "engines"), [
    ("fast", "fast", {"agentdebugx"}),
    (None, "standard", {"agentdebugx", "chief"}),
    ("deep", "deep", {"agentdebugx", "chief", "trajdebug"}),
])
def test_task_diagnosis_levels_dispatch_the_expected_engines(tmp_path, provider, mode, expected_mode, engines):
    endpoint, requests, state = provider
    state.update(critical_step=1, extra_request_reply=chief_answer)
    app = create_app(Settings(data_dir=tmp_path, base_url=endpoint, model="fixture-model", api_key="fixture-key"))
    trace_id = app.state.store.add_trace(pipeline_trace())["id"]
    body = {"name": "Diagnosis levels", "trace_ids": [trace_id], "start": True, "prompt_language": "en"}
    if mode is not None:
        body["diagnosis_mode"] = mode

    with TestClient(app) as client:
        response = client.post("/api/tasks", json=body)
        assert response.status_code == 200, response.text
        task_id, run_id = (response.json()[key] for key in ("task_id", "run_id"))
        task = client.get(f"/api/tasks/{task_id}").json()
        config = task["runs"][0]["config"]
        assert task["diagnosis_mode"] == config["diagnosis_mode"] == expected_mode
        assert config["agentdebugx_prompt_profile"]
        assert ("chief_prompt_profile" in config) == ("chief" in engines)

        route = f"/api/tasks/{task_id}/runs/{run_id}/traces/{trace_id}"
        deadline = monotonic() + 15
        while True:
            job = client.get(route).json()["job"]
            if job["status"] in {"completed", "failed"} or monotonic() >= deadline:
                break
            sleep(0.05)
        assert job["status"] == "completed", job
        report = job["result"]
        stages = {call["stage"] for call in requests}
        assert "agentdebugx" in stages
        assert ("detection" in stages) == ("trajdebug" in engines)
        synthesis_inputs = [json.loads(call["request"]["messages"][1]["content"]) for call in requests
                            if call["request"]["messages"][0]["content"].startswith("You synthesize")]
        if expected_mode == "fast":
            assert report["algorithm"] == "AgentDebugX"
            assert "engine_runs" not in report and "synthesis" not in report
            assert synthesis_inputs == []
        else:
            assert set(report["engine_runs"]) == engines == set(report["comparison"]["engines"])
            assert all(run["status"] == "completed" for run in report["engine_runs"].values())
            assert len(synthesis_inputs) == 1 and set(synthesis_inputs[0]["conclusions"]) == engines
            assert report["synthesis"]["critical_step"] == 1
            assert job["review_status"] == "waived"
