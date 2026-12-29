"""Bounded upstream candidates, explicit mode and incumbent preservation."""

from copy import deepcopy

import pytest

from test_arbitration import scenario
from tracelens.diagnosis import grounded, upstream


def issue(step, source, affected, score=0.5):
    return dict(step_id=step, data_issue=dict(has_issue=True, source_step=source,
                                             explanation=f"Wrong refund facts in step {step}"),
                impact=dict(impact_score=score, affected_steps=affected))


def chain():
    tr, reports = scenario()
    tr.messages[3].content = "I sent the unapproved refund."
    reports["agentdebugx"]["evidence"] = []
    rows = reports["chief"]["official_output"]["candidates"]["candidate_error_steps"]
    rows[:] = [issue(1, None, [2, 3]), issue(2, 1, [3]), issue(3, 1, [], 0.9)]
    return tr, reports, rows


def test_explicit_consumption_can_recover_a_non_head_but_cannot_change_deep():
    tr, reports, _ = chain()
    before = deepcopy(reports)
    out = upstream.select(tr, reports, mode="standard")
    assert out.heads == (2, 3) and out.incumbent == 3
    assert out.pick == grounded.Pick(1, "shared_input")
    assert out.alternatives[0].direct_input
    deep = upstream.select(tr, reports, mode="deep")
    assert deep.pick == grounded.select(tr, reports, mode="deep")
    assert deep.pick.step == 3 and not deep.alternatives
    assert reports == before
    reports["trajdebug"] = {"attribution": {"critical_step": 1}}
    assert upstream.select(tr, reports, mode="standard") == out


@pytest.mark.parametrize("case", ["non_issue", "future", "bool", "missing", "duplicate", "unjudgable",
                                  "no_text", "empty", "tool", "no_connection"])
def test_does_not_promote_unverified_steps(case):
    tr, reports, rows = chain()
    data = rows[0]["data_issue"]
    if case == "non_issue":
        data["has_issue"] = False
    elif case == "future":
        data["source_step"] = 2
    elif case == "bool":
        data["source_step"] = True
    elif case == "missing":
        del data["source_step"]
    elif case == "duplicate":
        rows.append(deepcopy(rows[0]))
    elif case == "unjudgable":
        tr.messages[1].judgable = False
    elif case == "no_text":
        data["explanation"] = " "
    elif case == "empty":
        tr.messages[1].content = " "
    elif case == "tool":
        tr.messages[1].role = "tool"
    else:
        rows[0]["impact"]["affected_steps"] = [2]
        rows[2]["data_issue"]["source_step"] = 2
    assert not upstream.select(tr, reports, mode="standard").alternatives


def test_distant_impact_without_consumption_preserves_baseline_and_rejects_bogus_detector():
    tr, reports, rows = chain()
    rows[1]["data_issue"]["source_step"] = rows[2]["data_issue"]["source_step"] = None
    rows[0]["impact"]["impact_score"] = 1.0
    finding = dict(event_id="step-2", step_index=1, failure_mode={"mode_id": "wrong"})
    reports["agentdebugx"]["engine_detection"] = {"findings": [finding]}
    out = upstream.select(tr, reports, mode="standard")
    assert out.pick.step == 3 and out.alternatives[0].promotion is None
    finding["event_id"] = "step-1"
    assert upstream.select(tr, reports, mode="standard").pick == grounded.Pick(1, "propagation")
    rows[0]["impact"]["affected_steps"] = [3, 3, 2_000, False, 0]
    assert upstream.select(tr, reports, mode="standard").pick.step == 3


@pytest.mark.parametrize("score", [None, 1.2, True, "1", -1, float("nan"), 0.4])
def test_cannot_use_bad_or_lower_impact_for_dominance(score):
    tr, reports, rows = chain()
    rows[0]["data_issue"]["source_step"] = 0
    rows[0]["impact"]["impact_score"] = score
    assert upstream.select(tr, reports, mode="standard").pick.step == 3


def test_only_a_verified_direct_citation_can_supplement_an_inherited_source():
    tr, reports, rows = chain()
    rows[0]["data_issue"]["source_step"] = 0
    ref = dict(step=1, quote="issue_refund()", source_kind="compressed")
    reports["agentdebugx"]["evidence"] = [ref]
    assert upstream.select(tr, reports, mode="standard").pick.step == 3
    ref["source_kind"] = "original"
    assert upstream.select(tr, reports, mode="standard").pick.step == 1
    ref["step"] = 3
    assert upstream.select(tr, reports, mode="standard").pick.step == 3


def test_rank_is_deterministic_bounded_and_uses_only_available_engines():
    tr, reports, rows = chain()
    for i in range(4, 30):
        tr.messages.append(tr.messages[3].model_copy(update={"step": i}))
    for report in reports.values():
        report["attribution"]["critical_step"] = 29
    rows[:] = [issue(s, None, [29]) for s in range(1, 29)] + [issue(29, 5, [])]
    d = upstream.select(tr, reports, mode="standard")
    assert d.pick.step == 5 and d.heads == (29,)
    assert len(d.alternatives) == 2
    rows.reverse()
    assert d == upstream.select(tr, reports, mode="standard")
    del reports["agentdebugx"]
    only = upstream.select(tr, reports, mode="standard")
    assert only.pick == grounded.Pick(29, "single", "chief") and not only.alternatives
    assert upstream.select(tr, reports, mode="deep").pick.step is None
    tr.outcome = "succeeded"
    assert upstream.select(tr, reports, mode="standard").pick.step is None
