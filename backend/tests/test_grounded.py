"""Dual policy, pinned deep mode, evidence direction and one-call contract."""

from copy import deepcopy
import json

import pytest

from test_arbitration import scenario
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.diagnosis import compact, grounded


def consuming_step():
    trace, reports = scenario()
    trace.messages[3].content = "Refund completed."
    reports["agentdebugx"]["evidence"] = [
        {"step": 2, "quote": "refunded", "original_matched": True},
        {"step": 0, "quote": "without approval", "original_matched": True},
    ]
    row = reports["chief"]["official_output"]["candidates"]["candidate_error_steps"][1]
    row.update(data_issue={"has_issue": True, "source_step": 2}, impact={"affected_steps": []})
    return trace, reports


async def test_isolate_mode_even_if_a_deep_engine_failed():
    trace, reports = consuming_step()
    before = deepcopy(reports)
    # With identical two surviving reports, only an explicit standard run may promote the earlier event.
    deep = await grounded.synthesize(trace, reports, None, mode="deep", explain=False)
    old = await compact.synthesize_compact(trace, reports, None, explain=False)
    assert deep["critical_step"] == old["critical_step"] == 3
    assert deep["route"] == "frozen"
    standard = await grounded.synthesize(trace, reports, None, mode="standard")
    assert standard["critical_step"] == 2 and standard["route"] == "upstream"
    assert standard["status"] == "reused" and standard["calls"] == 0
    assert reports == before
    reports["trajdebug"] = {"attribution": {"critical_step": 1, "summary": "private"}}
    assert await grounded.synthesize(trace, reports, None, mode="standard") == standard
    with pytest.raises(ValueError):
        grounded.select(trace, reports, mode="other")


@pytest.mark.parametrize("source", [None, True, 3, 4, -1, 1])
def test_terminal_needs_an_earlier_source_on_the_eligible_path(source):
    trace, reports = consuming_step()
    row = reports["chief"]["official_output"]["candidates"]["candidate_error_steps"][1]
    row["data_issue"]["source_step"] = source
    assert grounded.select(trace, reports, mode="standard").step == 3


@pytest.mark.parametrize("risk", ["ambiguous", "consumer", "missing_impact", "continued", "bad_quote", "compressed"])
def test_protect_genuine_decisions_and_unverified_alternatives(risk):
    trace, reports = consuming_step()
    rows = reports["chief"]["official_output"]["candidates"]["candidate_error_steps"]
    if risk == "ambiguous":
        rows.append(deepcopy(rows[1]))
    elif risk == "consumer":
        rows[1]["impact"]["affected_steps"] = [4]
    elif risk == "missing_impact":
        rows[1].pop("impact")
    elif risk == "continued":
        trace.messages.append(trace.messages[3].model_copy(update={"step": 4}))
    elif risk == "bad_quote":
        reports["agentdebugx"]["evidence"][0]["quote"] = "unseen"
    else:
        reports["agentdebugx"]["evidence"][0]["source_kind"] = "compressed"
    assert grounded.select(trace, reports, mode="standard").step == 3


async def test_degraded_single_keeps_its_identity_and_location_without_consensus():
    trace, reports = consuming_step()
    del reports["chief"]
    v = await grounded.synthesize(trace, reports, None, mode="standard")
    assert (v["critical_step"], v["single_engine"], v["route"]) == (2, "agentdebugx", "single")
    assert v["status"] == "reused" and v["requests"] == 0
    assert (await grounded.synthesize(trace, reports, None, mode="deep"))["status"] == "unavailable"
    trace.outcome = "succeeded"
    assert grounded.select(trace, reports, mode="standard").step is None
    trace.outcome = "failed"
    for bad in [True, -1, None, 0, 10]:
        reports["agentdebugx"]["attribution"]["critical_step"] = bad
        assert grounded.select(trace, reports, mode="standard").step is None


def test_only_one_valid_head_counts_as_a_single_source():
    trace, reports = consuming_step()
    reports["chief"]["attribution"]["critical_step"] = None
    assert grounded.select(trace, reports, mode="standard") == grounded.Pick(2, "single", "agentdebugx")


REPORT = dict(action=0, anchor="refund", basis=1, relation="result",
              fault="Refund issued without approval", impact="Funds were returned.")


@pytest.mark.parametrize("edit,expected", [
    ({}, "explained"), ({"basis": 2, "relation": "conflict"}, "explained"),
    ({"basis": 2}, "unbound"), ({"basis": 2, "relation": "omission"}, "unbound"),
    ({"basis": 3}, "unbound"), ({"basis": 1, "relation": "conflict"}, "unbound"),
    ({"basis": -1}, "unbound"), ({"basis": 4}, "unbound"),
    ({"anchor": "nonexistent"}, "unbound"), ({"anchor": "()"}, "unbound"),
    ({"action": 1}, "unbound"), ({"basis": 0}, "unbound"), ({"impact": REPORT["fault"]}, "unbound"),
])
def test_anchor_direction_and_goals_cannot_substitute_for_an_observed_result(edit, expected):
    refs = [{"step": 1, "quote": "refund()"}, {"step": 2, "quote": "refunded"},
            {"step": None, "quote": "Require approval"}, {"step": 0, "quote": "Not authorized"}]
    v = grounded.checked(json.dumps({**REPORT, **edit}), 1, refs, "en")
    assert v["status"] == expected
    if expected == "explained":
        assert v["relation"] == edit.get("relation", "result")
        assert v["anchor"] in v["evidence"][0]["quote"]
        assert v["cause"] == "Refund issued without approval. Funds were returned."
    else:
        assert not {"evidence", "cause"}.intersection(v)


@pytest.mark.parametrize("reply,status", [
    ({}, "abstained"), ({**REPORT, "step": 1}, "format"), ({**REPORT, "action": False}, "format"),
    ({**REPORT, "relation": "conflict", "anchor": "Refund"}, "explained"),
])
async def test_explanation_is_single_pass_and_does_not_accept_a_location(reply, status, tmp_path, provider):
    trace, reports = consuming_step()
    endpoint, calls, state = provider
    state["extra_reply"] = lambda _: reply
    settings = Settings(model="mock", base_url=endpoint, data_dir=tmp_path, prompt_language="en")
    result = await grounded.synthesize(trace, reports, settings, mode="deep")
    assert result["critical_step"] == 3 and result["status"] == status
    assert result["calls"] == result["requests"] == len(calls) == 1
    messages = calls[0]["request"]["messages"]
    assert "counterevidence" in messages[0]["content"]
    assert not any(t in messages[1]["content"] for t in ["SECRET_GOLD", "critical_error_step", "agentdebugx"])
