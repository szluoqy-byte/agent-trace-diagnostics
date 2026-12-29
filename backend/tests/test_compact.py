"""Compact selection is independent of model answers and labels."""

import pytest

from test_arbitration import scenario
from test_trajdebug import pipeline_trace, provider
from test_synthesis import engine_reports
from tracelens.config import Settings
from tracelens.diagnosis.arbitration import choices
from tracelens.diagnosis.compact import evidence_step, synthesize_compact


def pick(trace, reports):
    return evidence_step(reports, choices(trace, reports))


@pytest.mark.parametrize("score,expected", [(0.8, 2), (0.9, 2), (0.2, 3), (True, 3), (None, 3), (1.5, 3)])
def test_only_comparable_impact_can_advance_an_earlier_head(score, expected):
    trace, reports = scenario()
    rows = reports["chief"]["official_output"]["candidates"]["candidate_error_steps"]
    rows[1]["impact"] = {"impact_score": 0.8}
    rows.append({"step_id": 2, "impact": {"impact_score": score}})
    assert pick(trace, reports) == expected
    assert pick(trace, dict(reversed(list(reports.items())))) == expected
    del rows[1]["impact"]
    assert pick(trace, reports) == 3


def test_added_origin_requires_both_active_error_and_link():
    trace, reports = scenario()
    assert pick(trace, reports) == 3
    reports["trajdebug"] = {"attribution": {"critical_step": 3},
                            "instances": [{"terminal_relevant": True, "fix_status": "active", "origin_step": 1}]}
    assert pick(trace, reports) == 1
    rows = reports["chief"]["official_output"]["candidates"]["candidate_error_steps"]
    rows[1]["data_issue"].pop("source_step")
    rows[0].pop("impact")
    assert pick(trace, reports) == 3
    trace.outcome = "succeeded"
    assert pick(trace, reports) is None


def reference(step, quote):
    return {"step": step, "quote": quote, "original_matched": True}


async def test_verified_same_step_reuse_only():
    trace, reports = scenario()
    reports["chief"]["evidence"] = [reference(3, "refund complete")]
    result = await synthesize_compact(trace, reports, None)
    assert result["status"] == "reused" and result["calls"] == 0
    assert result["cause"] == reports["chief"]["attribution"]["summary"]
    for ref in (reference(3, "fictitious"), reference(2, "refund complete")):
        reports["chief"]["evidence"] = [ref]
        result = await synthesize_compact(trace, reports, None, explain=False)
        assert result["critical_step"] == 3 and result["status"] == "step_only"
        assert "cause" not in result
    result = await synthesize_compact(trace, {"chief": reports["chief"]}, None)
    assert result["status"] == "unavailable" and result["calls"] == 0


@pytest.mark.parametrize("answer,expected", [
    (dict(cause="错误说明", quote="refund complete", basis=2, support="refunded", step=1), "explained"),
    (dict(cause="错误说明", quote="issue_refund()", basis=2, support="refunded"), "unbound"),
    (dict(cause="错误说明", quote="refund complete", basis=2, support="unseen"), "unbound"),
    (dict(cause="错误说明", quote="refund complete", basis=3, support="refund complete"), "unbound"),
    ({}, "abstained"),
])
async def test_explanation_cannot_change_selection_and_quotes_must_be_in_excerpts(tmp_path, provider, answer, expected):
    endpoint, requests, state = provider
    state["extra_reply"] = lambda _: answer
    trace = pipeline_trace()
    trace.messages[3].content = "refund complete"
    reports = engine_reports()
    settings = Settings(base_url=endpoint, model="fixture", data_dir=tmp_path)
    outcome = await synthesize_compact(trace, reports, settings)
    assert len(requests) == outcome["calls"] == outcome["requests"] == 1
    assert "SECRET_GOLD" not in str(requests[0]["request"])
    assert outcome["critical_step"] == 3 and outcome["status"] == expected
    if expected == "explained":
        assert [ref["step"] for ref in outcome["evidence"]] == [3, 2]
        for ref in outcome["evidence"]:
            assert trace.messages[ref["step"]].content[ref["start"]:ref["end"]] == ref["quote"]
    else:
        assert "cause" not in outcome and "evidence" not in outcome
