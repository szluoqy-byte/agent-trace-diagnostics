"""Run-time guarantees for the R107 workbench policy."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from test_lightweight import run, store_report
from test_trajdebug import pipeline_trace
from test_upstream import chain
from tracelens.config import Settings
from tracelens.diagnosis import arbitration, lightweight, root_baseline, root_runtime
from tracelens.diagnosis.review_policy import review_issue
from tracelens.diagnosis.root_weights import WEIGHTS
from tracelens.diagnosis.synthesis import project_synthesis, review_target
from tracelens.evaluation.event_explanation import Reason
from tracelens.evaluation.event_selection import Decision
from tracelens.workflows.discovery.scope import collect_case


def configured(tmp_path):
    return Settings(data_dir=tmp_path, base_url="https://example.invalid", model="fixture",
                    prompt_language="zh", api_key="test-private-credential")


def test_fixed_weights_match_locked_training_export():
    path = Path(__file__).resolve().parents[2] / "docs/root-step-replay-params.json"
    assert WEIGHTS == json.loads(path.read_text())["fitted_on_B"]["decisive"]
    assert root_baseline.VERSION == "r107"


async def test_review_deduplication_and_cold_warm_fresh_usage(monkeypatch, tmp_path):
    trace = pipeline_trace()
    cfg = configured(tmp_path)
    sent = []

    async def complete(settings, body, parse):
        sent.append(body)
        return dict(**parse('{"findings":[]}'), calls=1, requests=2, prompt_tokens=8, completion_tokens=3)

    monkeypatch.setattr(arbitration, "complete_once", complete)
    body = {"messages": [{"role": "system", "content": "Use Chinese."}, {"role": "user", "content": "Chinese"}]}
    for fresh, hit in ((False, 0), (False, 1), (True, 0)):
        calls = root_runtime.Requests(trace, cfg, {"agentdebugx": {}, "chief": {}}, fresh)
        for _ in range(2):
            assert (await calls("explain", body))["status"] == "done"
        assert calls.usage == dict(calls=1-hit, requests=2*(1-hit), prompt_tokens=8*(1-hit),
                                   completion_tokens=3*(1-hit), cache_hits=hit)
    assert len(sent) == 2
    for updated in (replace(cfg, model="other"), replace(cfg, prompt_language="en")):
        await root_runtime.Requests(trace, updated, {"agentdebugx": {}}, False)("explain", body)
    assert len(sent) == 4 and "English" in sent[-1]["messages"][0]["content"]
    assert sent[-1]["messages"][1] == body["messages"][1]
    trace.outcome_deviation = "订单错发"
    await root_runtime.Requests(trace, cfg, {"agentdebugx": {}}, False)("explain", body)
    assert len(sent) == 5
    assert all(cfg.api_key not in p.read_text() for p in tmp_path.rglob("*.json"))


@pytest.mark.parametrize("status", ["http", "length", "done"])
async def test_invalid_or_failed_review_retains_original_and_bills_once(monkeypatch, tmp_path, status):
    trace, reports, _ = chain()
    reports["agentdebugx"].update(official_output={"audit": []}, usage={"requests": 7})
    native = deepcopy(reports)
    calls = []

    async def complete(*args):
        calls.append(1)
        return dict(status=status, output={"findings": "malformed"}, calls=1, requests=2,
                    prompt_tokens=12, completion_tokens=4)

    async def start(t, settings, members, mode, complete):
        await complete("scan", {})
        pytest.fail("more requests after failure")

    monkeypatch.setattr(root_baseline, "select", start)
    monkeypatch.setattr(arbitration, "complete_once", complete)
    result, summary = await root_runtime.refine(trace, configured(tmp_path), reports, mode="standard")
    assert summary is None and reports == native and len(calls) == 1
    a = result["agentdebugx"]
    assert a["root_review"]["status"] == "fallback" and a["usage"]["requests"] == 9
    assert a["attribution"] == reports["agentdebugx"]["attribution"] and "root_selection" not in a
    assert not list(tmp_path.rglob("*.json"))


async def test_changed_owner_preserves_native_report_and_prevents_shared_waiver(tmp_path, monkeypatch):
    trace, reports, _ = chain()
    trace.messages[1].content = "[observed tool] issue_refund()\n[response] issue_refund()"
    reports["agentdebugx"].update(official_output={"audit": []})
    for report in reports.values():
        report["attribution"].update(fix_suggestions=["wrong action"], critical_instance_id="old")
        report["evidence"] = [dict(step=3, original_matched=True, quote="unapproved refund")]
    saved = deepcopy(reports)
    reason = Reason(1, "退款时未检查授权，导致未授权退款。", "event_check",
                    ("issue_refund()",), 0, "without approval")

    async def fixed(t, settings, members, mode, complete):
        assert set(members) == {"agentdebugx", "chief"}
        pick = Decision(1, "owner", (1, 2))
        return root_baseline.Result(dict.fromkeys(members, pick), dict.fromkeys(members, reason), pick)

    monkeypatch.setattr(root_baseline, "select", fixed)
    result = await run(monkeypatch, trace, reports, settings=configured(tmp_path))
    assert reports == saved and result["official_output"] == saved["agentdebugx"]["official_output"]
    assert result["root_selection"]["original_step"] == 2
    assert result["attribution"]["category"] == "" and not result["attribution"]["fix_suggestions"]
    assert result["attribution"]["critical_instance_id"] is None
    assert result["evidence_summary"]["original"] == 2
    assert result["evidence"][0]["start"] == trace.messages[1].content.rindex("issue_refund()")
    assert result["comparison"]["state"] == "aligned" and review_issue(result) == "shared_review"
    assert review_target(result)[0]["critical_step"] == 1
    assert project_synthesis(result)["synthesis"] == result["synthesis"]
    data = {**trace.model_dump(), "agent_identity": {"name": "fixture"}}
    state, case = collect_case(data, result, {})
    assert state == "included" and case["step"] == 1 and case["source"] == "ai_unsettled"
    assert case["quote"] == "issue_refund()" and case["summary"] == reason.cause
    client, base, job, tid = store_report(tmp_path, trace, result)
    assert client.get(base + "/traces").json()["items"][0]["critical_step"] == 1
    assert client.get(f"/api/jobs/{job}/export").json()["job"]["result"]["synthesis"] == result["synthesis"]
    assert client.get(base + f"/traces/{tid}").json()["job"]["review_status"] != "waived"


async def test_unexplained_single_needs_human_cause_and_cannot_be_mined(tmp_path, monkeypatch):
    trace, reports, _ = chain()
    reports["agentdebugx"]["official_output"] = {"audit": []}

    async def fixed(t, settings, members, mode, complete):
        assert list(members) == ["agentdebugx"]
        return root_baseline.Result({"agentdebugx": Decision(1, "owner", (1,))}, {"agentdebugx": Reason(1)}, None)

    monkeypatch.setattr(root_baseline, "select", fixed)
    result = await run(monkeypatch, trace, reports, settings=configured(tmp_path), mode="fast")
    assert lightweight.needs_explanation(result) and not result["evidence"]
    data = {**trace.model_dump(), "agent_identity": {"name": "fixture"}}
    assert collect_case(data, result, {}) == ("missing_diagnosis", None)
    assert not lightweight.needs_explanation(reports["agentdebugx"])
    client, _, job, _ = store_report(tmp_path, trace, result, mode="fast")
    assert not client.post(f"/api/jobs/{job}/reviews", json={"decision": "confirmed"}).is_success
    manual = dict(decision="modified", critical_step=1, summary="缺少退款审批", category="approval")
    assert client.post(f"/api/jobs/{job}/reviews", json=manual).is_success
    assert collect_case(data, result, manual)[1]["summary"] == manual["summary"]


async def test_auxiliary_candidates_do_not_replace_the_saved_position(tmp_path):
    trace, reports, _ = chain()
    decisions = {e: Decision(r["attribution"]["critical_step"], "head", ()) for e, r in reports.items()}
    reasons = {e: Reason(d.step, "缺少审批") for e, d in decisions.items()}
    result = root_baseline.Result(decisions, reasons, decisions["chief"])
    saved = root_runtime._synthesis(trace, configured(tmp_path), "standard", result, reports)
    assert saved["critical_step"] == 3 and [item["step"] for item in saved["auxiliary_candidates"]] == [1]


async def test_partial_and_legacy_runs_skip_review(tmp_path):
    trace, reports, _ = chain()
    reports["agentdebugx"]["official_output"] = {"audit": []}
    for mode, members in (("dual_chief", reports), ("deep", reports), ("standard", {"chief": reports["chief"]})):
        assert await root_runtime.refine(trace, configured(tmp_path), members, mode=mode) == (members, None)
    trace.outcome = "succeeded"
    assert await root_runtime.refine(trace, configured(tmp_path), reports, mode="standard") == (reports, None)
