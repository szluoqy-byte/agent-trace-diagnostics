"""The lightweight arbitration experiment works on native reports only."""

import json

import pytest

from test_synthesis import engine_reports
from test_trajdebug import pipeline_trace, provider
from tracelens.config import Settings
from tracelens.diagnosis import arbitration as arb


def scenario():
    trace = pipeline_trace()
    trace.messages[2].role = "assistant"
    trace.messages[2].judgable = True
    reports = engine_reports()
    reports["agentdebugx"]["attribution"]["critical_step"] = 2
    reports["chief"]["official_output"] = {"candidates": {"candidate_error_steps": [
        {"step_id": 1, "data_issue": {"has_issue": True}, "impact": {"affected_steps": [3]}},
        {"step_id": 3, "data_issue": {"has_issue": True, "source_step": 1}},
    ]}}
    return trace, reports


def test_no_mutation_and_no_annotation_or_default_in_model_payload():
    trace, reports = scenario()
    original = json.dumps(reports)
    opts = arb.choices(trace, reports)
    assert opts.primary == [2, 3] and opts.anchor == 3 and opts.alternatives == (1,)
    assert opts.needs_judge
    body, refs = arb.request(trace, reports, opts, Settings())
    user = body["messages"][1]["content"]
    for private in ("SECRET_GOLD", "critical_error_step", "agentdebugx", "chief", "anchor", "primary"):
        assert private not in user
    assert set(json.loads(user)["candidate_hypotheses"]) == {"1", "2", "3"}
    for step, ref in refs.items():
        assert trace.messages[step].content[ref["start"]:ref["end"]] == ref["quote"]
    assert json.dumps(reports) == original


def test_source_is_not_automatically_faulty_and_fixed_instance_cannot_promote_it():
    trace, reports = scenario()
    reports["chief"]["official_output"]["candidates"]["candidate_error_steps"][1]["data_issue"].pop("source_step")
    inst = {"terminal_relevant": True, "origin_step": 1, "fix_status": "fixed_at_step_2"}
    reports["trajdebug"] = {"attribution": {"critical_step": 3}, "instances": [inst]}
    assert not arb.choices(trace, reports).alternatives
    inst["fix_status"] = "active"
    options = arb.choices(trace, reports)
    assert options.alternatives == (1,)
    assert arb.select(options, policy="upstream") == 1
    trace.messages[1].judgable = False
    assert not arb.choices(trace, reports).alternatives


@pytest.mark.parametrize("pos", [False, 0, 2, 9, -1, "1", None])
def test_invalid_or_non_action_step_is_not_a_competing_candidate(pos):
    reports = engine_reports()
    reports["agentdebugx"]["attribution"]["critical_step"] = pos
    assert arb.choices(pipeline_trace(), reports).steps == [3]


def test_decision_is_invariant_to_report_order_and_unrelated_text_mentions():
    trace, reports = scenario()
    one = arb.choices(trace, reports)
    reports["chief"]["attribution"]["summary"] = "step0 step1 step2"
    assert one == arb.choices(trace, dict(reversed(list(reports.items()))))
    assert arb.select(one, {"status": "abstained"}) == one.structural
    assert arb.select(one, {"status": "invalid", "step": 9}) == one.structural
    assert arb.choices(trace, {"chief": reports["chief"]}) is None
    trace.outcome = "succeeded"
    assert arb.choices(trace, reports) is None


@pytest.mark.parametrize("step, basis, status", [
    (None, None, "abstained"), (0, 3, "invalid"), (2, 2, "unbound"), (1, 5, "unbound"), (1, 2, "supported")
])
def test_vote_requires_a_candidate_and_an_independent_execution_record(step, basis, status):
    t, reports = scenario()
    opts = arb.choices(t, reports)
    _, refs = arb.material(t, reports, opts)
    vote = arb.check_vote(json.dumps(dict(step=step, basis=basis, cause="核对")), opts, refs)
    assert vote["status"] == status
    if status == "supported":
        assert [ref["step"] for ref in vote["evidence"]] == [1, 2]
        assert arb.select(opts, vote) == 1
    else:
        assert arb.select(opts, vote) == opts.structural


def test_noncompetitive_or_late_symptom_does_not_displace_causal_candidate():
    opts = arb.Choices({"chief": 1, "agentdebugx": 2}, 1, (), (), ())
    vote = {"status": "supported", "step": 2, "evidence": [{"step": 2}, {"step": 1}]}
    assert arb.select(opts, vote, policy="all") == 2
    assert not opts.needs_judge and arb.select(opts, vote) == 1
    opts = arb.Choices({"chief": 1, "trajdebug": 2}, 1, (), (), ())
    assert opts.needs_judge and arb.select(opts, vote) == 2
    vote["evidence"][1]["step"] = 3
    assert arb.select(opts, vote) == 1


@pytest.mark.parametrize("language", ["zh", "en"])
async def test_one_call_ceiling_no_silent_format_retry_and_no_agreement_call(tmp_path, provider, language):
    trace, reports = scenario()
    endpoint, requests, state = provider
    cfg = Settings(base_url=endpoint, model="fixture", prompt_language=language, data_dir=tmp_path, max_tokens=1024)
    state["extra_reply"] = lambda _: {"step": "invalid"}
    r = await arb.adjudicate(trace, reports, arb.choices(trace, reports), cfg)
    assert r["status"] == "format" and r["requests"] == r["calls"] == 1
    assert requests[0]["request"]["max_tokens"] == 1024
    assert arb.INSTRUCTIONS[language] in requests[0]["request"]["messages"][0]["content"]
    reports["agentdebugx"]["attribution"]["critical_step"] = 3
    r = await arb.adjudicate(trace, reports, arb.choices(trace, reports), cfg)
    assert r["requests"] == 0 and len(requests) == 1


async def test_selective_execution_skips_controls_and_discards_rejected_explanations(tmp_path, provider):
    endpoint, requests, state = provider
    cfg = Settings(base_url=endpoint, model="fixture", data_dir=tmp_path)
    trace, reports = scenario()
    state["extra_reply"] = lambda _: {"step": 2, "basis": 3, "cause": "other explanation"}
    rule = await arb.arbitrate(trace, reports, cfg, policy="linked")
    assert rule["calls"] == 0 and not requests
    confirmed = await arb.arbitrate(trace, reports, cfg, policy="confirmed")
    assert len(requests) == 1 and confirmed["critical_step"] == 3 and "cause" not in confirmed
    reports["chief"]["attribution"]["critical_step"] = 1
    result = await arb.arbitrate(trace, reports, cfg)
    assert len(requests) == 1 and result["critical_step"] == 1 and result["calls"] == 0
    full = await arb.arbitrate(trace, reports, cfg, policy="all")
    assert len(requests) == 2 and full["critical_step"] == 2 and full["cause"] == "other explanation"
