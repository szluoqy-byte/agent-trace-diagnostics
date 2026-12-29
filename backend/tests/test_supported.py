"""The low-cost variant reuses native evidence and does not rewrite an unsupported summary."""

import json

import pytest

from test_grounded import consuming_step
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.diagnosis import explanation, supported


@pytest.mark.parametrize("hints,quotes,expected", [
    ({"chief.summary": "one"}, [], False),
    ({"chief.summary": "one", "agentdebugx.summary": "one"}, [], False),
    ({"chief.summary": "one", "agentdebugx.summary": "two"}, [], True),
    ({"chief.summary": "one"}, ["command"], True),
    ({"chief.issue": "local fault"}, [], True),
    ({"trajdebug.error": "active error"}, [], True),
    ({"trajdebug.constraint": "unchanged requirement"}, [], False),
    ({}, ["unexplained text"], False),
])
def test_need_a_signal_beyond_an_unsupported_summary(hints, quotes, expected):
    facts = explanation.Findings(hypotheses=hints, extracts=quotes)
    assert supported.has_lead(facts) is expected


async def test_standard_fallback_cannot_take_support_from_an_excluded_engine():
    trace, reports = consuming_step()
    del reports["chief"]
    reports["agentdebugx"].pop("evidence")
    reports["trajdebug"] = {"attribution": {"critical_step": 2, "summary": "another view"}}
    v = await supported.synthesize(trace, reports, None, mode="standard")
    assert (v["route"], v["single_engine"], v["status"]) == ("single", "agentdebugx", "step_only")
    assert v["critical_step"] == 2 and v["requests"] == v["calls"] == 0
    assert "cause" not in v


async def test_reuse_precedes_generation_and_selection_is_not_inferred_from_report_count():
    trace, reports = consuming_step()
    normal = await supported.synthesize(trace, reports, None, mode="standard")
    assert normal["status"] == "reused" and normal["critical_step"] == 2 and normal["calls"] == 0
    deep = await supported.synthesize(trace, reports, None, mode="deep")
    assert deep["status"] == "step_only" and deep["critical_step"] == 3
    trace.outcome = "unknown"
    assert (await supported.synthesize(trace, reports, None, mode="deep"))["status"] == "unavailable"


@pytest.mark.parametrize("reply,status", [
    ({"action": 0, "basis": 1, "cause": "Refund without approval."}, "explained"),
    ({"action": 0, "basis": 0, "cause": "Unsupported."}, "unbound"),
    ({}, "abstained"),
])
async def test_single_call_uses_original_request_and_offsets(tmp_path, provider, reply, status):
    trace, reports = consuming_step()
    reports["chief"]["official_output"]["candidates"]["candidate_error_steps"][1]["data_issue"].update(
        explanation="Reported a refund without confirmed authorization")
    endpoint, calls, state = provider
    state["extra_reply"] = lambda _: reply
    cfg = Settings(model="fixture", data_dir=tmp_path, base_url=endpoint)
    before, pending = supported.prepare(trace, reports, cfg, mode="deep")
    assert pending == explanation.request(trace, 3, explanation.collect(trace, reports, 3), cfg)
    assert (await supported.synthesize(trace, reports, cfg, mode="deep", explain=False))["calls"] == 0
    r = await supported.synthesize(trace, reports, cfg, mode="deep")
    assert r["critical_step"] == before["critical_step"] == 3 and r["status"] == status
    assert r["requests"] == r["calls"] == len(calls) == 1
    assert "SECRET_GOLD" not in json.dumps(calls[0]["request"])
    if status == "explained":
        assert r["evidence"][0]["quote"] == trace.messages[3].content
    else:
        assert not {"cause", "evidence"}.intersection(r)
