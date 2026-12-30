"""Production modes must preserve the evaluated position across storage, review and reuse."""

from copy import deepcopy
import json

from fastapi.testclient import TestClient
import pytest

from test_grounded import consuming_step
from test_model_rate_limit import rpm_error
from test_synthesis import engine_reports
from test_trajdebug import pipeline_trace, provider
from test_upstream import chain
from tracelens.config import Settings
from tracelens.diagnosis import guarded, lightweight, orchestrator
from tracelens.diagnosis.review_policy import review_issue
from tracelens.diagnosis.synthesis import project_synthesis, review_target
from tracelens.main import create_app
from tracelens.model_runtime.errors import ModelError
from tracelens.workflows.discovery.scope import collect_case


async def run(monkeypatch, trace, reports, *, mode="standard", settings=None):
    async def native(name, *_):
        if name not in reports:
            raise ModelError("unavailable")
        return {"schema_version": 2, "mode": "live", **reports[name]}

    async def progress(*_):
        pass

    monkeypatch.setattr(orchestrator, "_run_engine", native)
    return await orchestrator.diagnose_trace(trace, settings or Settings(model="test"), progress, mode=mode)


def store_report(tmp_path, trace, result, mode="standard"):
    app = create_app(Settings(data_dir=tmp_path, model="test", base_url="http://127.0.0.1:9/v1"))
    client = TestClient(app)
    store = app.state.store
    tid = store.add_trace(trace)["id"]
    task = client.post("/api/tasks", json={"name": "诊断", "trace_ids": [tid], "start": True,
                                          "diagnosis_mode": mode}).json()
    base = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
    job = store.run_rows(task["run_id"])[0]["job_id"]
    store.update(job, status="completed", result=result)
    return client, base, job, tid


async def test_auxiliary_never_promoted_or_mined_and_human_edit_wins(monkeypatch, tmp_path):
    trace, reports, rows = chain()
    rows[0]["impact"]["impact_score"] = 1
    reports["chief"]["evidence"] = [dict(step=3, quote="unapproved refund", original_matched=True)]
    before = deepcopy(reports)
    assert guarded.select(trace, reports, mode="standard").pick.step == 1
    result = await run(monkeypatch, trace, reports)
    assert before == reports
    saved = result["synthesis"]
    assert saved["critical_step"] == 3 and saved["explanation_source"] == "chief"
    assert saved["calls"] == saved["requests"] == 0
    assert [item["step"] for item in saved["auxiliary_candidates"]] == [1]
    assert [ref["step"] for ref in saved["evidence"]] == [3]
    data = {**trace.model_dump(), "agent_identity": {"name": "fixture"}}
    assert review_issue(result, data=data) is None  # Neither an uncited head nor a non-head is a competing cause.
    assert collect_case(data, result, {})[1]["step"] == 3
    client, base, job, tid = store_report(tmp_path, trace, result)
    detail = f"{base}/traces/{tid}"
    assert client.get(base + "/traces").json()["items"][0]["critical_step"] == 3
    assert client.get(detail).json()["job"]["result"]["synthesis"] == saved
    assert client.get(f"/api/jobs/{job}/export").json()["job"]["result"]["synthesis"] == saved
    markdown = client.get(f"/api/jobs/{job}/export?format=md").text
    assert "综合关键步骤：#3" in markdown and "上游辅助候选　#1" in markdown and "复用 CHIEF-S" in markdown
    edit = dict(decision="modified", critical_step=1, summary="缺少授权", category="approval")
    assert client.post(f"/api/jobs/{job}/reviews", json=edit).is_success
    assert client.get(base + "/traces").json()["items"][0]["critical_step"] == 1
    assert collect_case(data, result, edit)[1]["step"] == 1
    assert client.get(detail).json()["job"]["result"]["synthesis"] == saved
    assert client.post(base + "/reviews", json={"trace_ids": [tid], "decision": "reset"}).is_success
    assert client.get(base + "/traces").json()["items"][0]["critical_step"] == 3


async def test_partial_failure_never_changes_mode_or_creates_second_vote(monkeypatch):
    trace, reports = consuming_step()
    dual = await run(monkeypatch, trace, reports)
    deep = await run(monkeypatch, trace, reports, mode="deep")
    assert dual["synthesis"]["critical_step"] == 2
    assert deep["synthesis"]["critical_step"] == 3 and deep["synthesis"]["route"] == "frozen"
    assert review_issue(deep, data=trace.model_dump()) == "missing_root" and "auxiliary_candidates" not in deep["synthesis"]
    del reports["chief"]
    only = await run(monkeypatch, trace, reports)
    assert only["synthesis"]["single_engine"] == "agentdebugx" and review_issue(only, data=trace.model_dump()) is None
    assert only["synthesis"]["critical_step"] == 2 and only["synthesis"]["calls"] == 0
    deep = await run(monkeypatch, trace, reports, mode="deep")
    assert review_target(deep)[0]["critical_step"] is None


async def test_no_eligible_head_does_not_resurrect_primary_or_relocate_a_saved_cause(monkeypatch):
    trace, reports = consuming_step()
    result = await run(monkeypatch, trace, reports)
    invalid = project_synthesis(result, step_count=2)["synthesis"]
    assert invalid["critical_step"] is None and not invalid["evidence"] and "diagnosis" not in invalid
    assert result["synthesis"]["critical_step"] == 2
    trace.messages[2].judgable = trace.messages[3].judgable = False
    empty = await run(monkeypatch, trace, reports)
    assert review_target(empty)[0]["critical_step"] is None and review_issue(empty)


async def test_missing_explanation_requires_written_review_and_preserves_legacy(monkeypatch, tmp_path):
    trace = pipeline_trace()
    reports = engine_reports(second_step=1)
    for report in reports.values():
        report["attribution"]["summary"] = "未验证的同一假设"
    result = await run(monkeypatch, trace, reports)
    saved = result["synthesis"]
    assert saved["explanation_status"] == "step_only" and saved["critical_step"] == 1
    assert "未验证" not in saved["summary"] and review_issue(result)
    data = {**trace.model_dump(), "agent_identity": {"name": "fixture"}}
    assert collect_case(data, result, {}) == ("missing_diagnosis", None)
    client, base, job, tid = store_report(tmp_path, trace, result)
    batch = client.post(base + "/reviews", json={"decision": "confirmed", "trace_ids": [tid]}).json()
    assert batch["updated"] == 0 and "根因" in batch["skipped"][0]["reason"]
    body = dict(decision="confirmed", **review_target(result)[0])
    assert client.post(f"/api/jobs/{job}/reviews", json=body).status_code == 422
    assert client.post(f"/api/jobs/{job}/reviews", json={**body, "decision": "modified", "summary": "  "}).status_code == 422
    body.update(decision="modified", summary="缺少授权直接退款")
    assert client.post(f"/api/jobs/{job}/reviews", json=body).is_success
    assert collect_case(data, result, body)[1]["source"] == "modified"
    legacy = {**result, "attribution_check": {}, "synthesis": {"status": "completed", "summary": "原始报告"}}
    before = deepcopy(legacy)
    assert review_issue(legacy) is None and review_target(legacy)[0]["summary"] == "原始报告"
    assert before == legacy


@pytest.mark.parametrize("reply,state", [
    ({"action": 0, "basis": 1, "cause": "未经授权就声称已退款"}, "explained"),
    ({"action": 1, "basis": 0, "cause": "wrong action"}, "unbound"),
    ({"critical_step": 1, "cause": "move"}, "format"),
    ({}, "abstained"),
])
async def test_model_can_explain_but_not_reselect(monkeypatch, tmp_path, provider, reply, state):
    endpoint, calls, config = provider
    config["extra_reply"] = lambda _: reply
    trace, reports, _ = chain()
    settings = Settings(data_dir=tmp_path, model="fixture", base_url=endpoint, max_retries=0)
    result = await run(monkeypatch, trace, reports, settings=settings)
    saved = result["synthesis"]
    assert saved["critical_step"] == 3 and saved["explanation_status"] == state
    assert saved["requests"] == len(calls) == saved["calls"] == 1
    assert review_target(result)[0]["critical_step"] == 3
    assert "SECRET_GOLD" not in json.dumps(calls[0]["request"])
    if state == "explained":
        assert saved["diagnosis"]["root_cause"] == reply["cause"]
        assert saved["evidence"][1]["source_kind"] == "task"
        client, _, job, _ = store_report(tmp_path / "exports", trace, result)
        text = client.get(f"/api/jobs/{job}/export?format=md").text
        assert "任务要求" in text and "#None" not in text
    else:
        assert not saved["evidence"] and "diagnosis" not in saved
        assert lightweight.needs_explanation(result) and review_issue(result)


@pytest.mark.parametrize("stream", [False, True])
async def test_explanation_resumes_limited_request_without_reselecting(monkeypatch, tmp_path, provider, stream):
    endpoint, calls, config = provider
    config["extra_reply"] = lambda _: {}
    attempts = []

    def throttle_first(request):
        attempts.append(request)
        if len(attempts) == 1:
            return 400, {"Retry-After": "0.05"}, rpm_error()

    config["http_override"] = throttle_first
    trace, reports, _ = chain()
    settings = Settings(data_dir=tmp_path, model="fixture", base_url=endpoint, max_retries=0, stream=stream)
    saved = (await run(monkeypatch, trace, reports, settings=settings))["synthesis"]
    assert saved["requests"] == len(attempts) == 2 and saved["calls"] == len(calls) == 1
    assert attempts[0] == attempts[1] and saved["critical_step"] == 3
    assert saved["explanation_status"] == "abstained"


async def test_provider_failure_keeps_selected_step_and_only_public_error(monkeypatch, tmp_path, provider):
    endpoint, _, config = provider
    config["http_override"] = lambda _: (401, {}, {"error": {"message": "private returned payload"}})
    trace, reports, _ = chain()
    settings = Settings(data_dir=tmp_path, model="fixture", base_url=endpoint, max_retries=0)
    result = await run(monkeypatch, trace, reports, settings=settings)
    saved = result["synthesis"]
    assert saved["status"] == "failed" and saved["failure"] == "http" and saved["http_status"] == 401
    assert saved["requests"] == saved["calls"] == 1 and "prompt_tokens" not in saved
    assert "private returned payload" not in json.dumps(result)
    assert review_target(result)[0]["critical_step"] == 3 and review_issue(result)
    assert "diagnosis" not in saved
