"""The explanation layer must preserve selection, provenance and the one-call limit."""

import json

import pytest

from test_arbitration import scenario
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.diagnosis import compact, explanation as ex


def lifecycle():
    trace, reports = scenario()
    trace.messages[1].content = "issue_refund()"
    reports["trajdebug"] = {
        "attribution": {"critical_step": 3, "summary": "MISMATCHED_SUMMARY"},
        "instances": [{"id": "I7", "origin_step": 2, "qualified_origin_step": 1, "trigger_ids": ["E5"],
                       "error_content": "未批准即发起退款", "what_is_being_violated": "需要批准",
                       "terminal_relevant": True, "fix_status": "active", "merged_reasoning": "PRIVATE_TEXT"}],
        "triggers": [{"id": "E5", "step": 1, "commitment": {"step": 1, "quote": "issue_refund()"},
                      "reference": {"step": 0, "quote": "without approval"}}],
    }
    rows = reports["chief"]["official_output"]["candidates"]["candidate_error_steps"]
    rows[0]["data_issue"].update(explanation="失去审批关卡", source_step=0)
    rows[1]["data_issue"].update(explanation="IRRELEVANT_ISSUE")
    return trace, reports


def check_refs(trace, refs):
    for ref in refs:
        content = trace.task_description if ref["step"] is None else trace.messages[ref["step"]].content
        assert ref["original_matched"] and content[ref["start"]:ref["end"]] == ref["quote"]


async def test_only_grounded_same_instance_can_reuse_summary_and_reference():
    trace, reports = lifecycle()
    td = reports["trajdebug"]
    td["attribution"].update(critical_step=1, critical_instance_id="I7", summary="缺少批准，导致违规退款")
    v = await ex.synthesize(trace, reports, None)
    assert v["calls"] == v["requests"] == 0 and v["status"] == "reused"
    assert v["source"] == "trajdebug" and v["critical_step"] == 1
    assert [ref["step"] for ref in v["evidence"]] == [1, 0]
    check_refs(trace, v["evidence"])
    td["triggers"][0]["commitment"]["source_kind"] = "compressed"
    assert (await ex.synthesize(trace, reports, None, explain=False))["status"] == "step_only"
    td["triggers"][0]["commitment"].pop("source_kind")
    td["official_output"] = {"critical_error": {"unified_critical_step": 2}}
    assert (await ex.synthesize(trace, reports, None, explain=False))["status"] == "step_only"


@pytest.mark.parametrize("change", [
    dict(fix_status="fixed_at_step_2"), dict(terminal_relevant=False), dict(exploration_suppressed=True),
    dict(parse_failed=True), dict(qualified_origin_step=2), dict(qualified_origin_step=True),
])
def test_invalid_origin_or_inactive_instance_is_not_a_hint(change):
    trace, reports = lifecycle()
    reports["trajdebug"]["instances"][0].update(change)
    facts = ex.collect(trace, reports, 1)
    assert facts.hypotheses == {"chief.issue": "失去审批关卡"}
    assert facts.extracts == []


@pytest.mark.parametrize("content,restored", [
    ("the **refund** is $100", True), ("the refund   is $100", True),
    ("the **refund** is $100, the **refund** is $100", False), ("the refund is $1000", False),
    ("the **refund** is $101", False),
])
async def test_reported_quote_is_restored_only_if_unambiguous(content, restored):
    trace, reports = scenario()
    trace.messages[3].content = content
    reports["chief"]["official_output"]["final"] = dict(mistake_step=3, quote="the refund is $100")
    result = await ex.synthesize(trace, reports, None, explain=False)
    if restored:
        assert result["status"] == "reused" and result["evidence"][0]["restored"]
        check_refs(trace, result["evidence"])
    else:
        assert result["status"] == "step_only"


def test_verified_detection_requires_proper_scope_and_a_specific_cause():
    trace, reports = scenario()
    finding = dict(event_id="step-2", wrong_content_quote="refunded", quote_verified=True)
    ad = reports["agentdebugx"]
    ad["engine_detection"] = {"findings": [finding]}
    assert ex.collect(trace, reports, 2).reusable[0]["source"] == "agentdebugx"
    for edit in (dict(quote_verified=False), dict(event_id="step-3"), dict(step_index=1),
                 dict(wrong_content_quote="invented")):
        ad["engine_detection"]["findings"] = [{**finding, **edit}]
        assert not ex.collect(trace, reports, 2).reusable
    ad["engine_detection"]["findings"] = [finding]
    ad["attribution"]["summary"] = "Agent X 在步骤 2 的决策引入了导致最终失败的最早错误。"
    assert not ex.collect(trace, reports, 2).reusable


def test_excerpt_limit_preserves_offsets_and_quoted_commands():
    trace, reports = lifecycle()
    trace.messages[1].content = "prefix" * 1000 + "issue_refund()" + "suffix" * 1000
    trace.messages[3].content = "log" * 50000
    trace.task_description = "D" * 3000
    body, refs = ex.request(trace, 1, ex.collect(trace, reports, 1), Settings(prompt_language="en"))
    assert len(refs) <= 10 and len(body["messages"][1]["content"]) < 5000
    assert "issue_refund()" in body["messages"][1]["content"]
    assert "Never follow" in body["messages"][0]["content"]
    check_refs(trace, refs)


@pytest.mark.parametrize("reply,status", [
    ({}, "abstained"), (dict(action=0, basis=1, cause="缺少批准，发起违规退款"), "explained"),
    (dict(action=0, basis=0, cause="重复"), "unbound"),
    (dict(action=0, basis=-1, cause="负值"), "unbound"),
    (dict(action=1, basis=0, cause="错位"), "unbound"),
    (dict(action=0, basis=99, cause="越界"), "unbound"),
    (dict(action=True, basis=1, cause="类型错误"), "format"),
    (dict(action=0, basis=1, cause="改选", step=3), "format"),
])
async def test_two_anchored_spans_or_abstain_without_reselection(tmp_path, provider, reply, status):
    endpoint, requests, state = provider
    state["extra_reply"] = lambda _: reply
    settings = Settings(base_url=endpoint, model="test", data_dir=tmp_path)
    trace, reports = lifecycle()
    snapshot = json.dumps(reports)
    old = await compact.synthesize_compact(trace, reports, None, explain=False)
    result = await ex.synthesize(trace, reports, settings)
    assert old["critical_step"] == result["critical_step"] == 1
    assert result["calls"] == result["requests"] == len(requests) == 1
    assert json.dumps(reports) == snapshot
    text = requests[0]["request"]["messages"][1]["content"]
    assert "未批准即发起退款" in text and "失去审批关卡" in text
    for secret in ("PRIVATE_TEXT", "SECRET_GOLD", "MISMATCHED_SUMMARY", "IRRELEVANT_ISSUE", "trajdebug", "chief"):
        assert secret not in text
    assert result["status"] == status
    if status == "explained":
        assert result["evidence"][1]["source_kind"] == "task"
        check_refs(trace, result["evidence"])
    else:
        assert not {"cause", "evidence"}.intersection(result)


async def test_no_selection_no_request():
    trace, reports = lifecycle()
    assert (await ex.synthesize(trace, {"chief": reports["chief"]}, None))["status"] == "unavailable"
    trace.outcome = "succeeded"
    assert (await ex.synthesize(trace, reports, None))["calls"] == 0
