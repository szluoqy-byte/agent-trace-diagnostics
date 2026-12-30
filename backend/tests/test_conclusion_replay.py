"""Offline-only recommendation experiments do not modify the workbench policy or reports."""

from copy import deepcopy

import pytest

from test_conclusion_status import current, citation
from tracelens.diagnosis.review_policy import review_issue
from tracelens.evaluation.conclusion_replay import FROZEN, grade, predict, recommended


def pair(*, rival=False, source="event_check", basis=0):
    data, report = current()
    for run in report["engine_runs"].values():
        member = run.get("report") or report
        member["root_selection"].update(version="r107", changed=True, original_step=3,
                                        candidates=[1, 3], source=source)
    proof = [citation(1, data["messages"][1]["content"]), citation(basis, data["messages"][basis]["content"], "support")]
    report["engine_runs"]["agentdebugx"]["report"]["evidence"] = proof
    report["synthesis"]["evidence"] = [dict(ref, engine="agentdebugx") for ref in proof]
    if rival:
        report["attribution_check"] = {"notes": []}
        report["comparison"]["state"] = "different"
        report["attribution"]["critical_step"] = 3
        report["root_selection"].update(changed=False, original_cited=True, source="original")
        report["evidence"] = [citation(3, data["messages"][3]["content"], None)]
    return data, report


def test_repeated_evidence_can_be_downgraded_offline_without_changing_production():
    data, report = current()
    assert review_issue(report, data=data) is None
    assert predict(report, data, version=FROZEN) == dict(failed=False, step=1, baseline=True, candidate=False)
    assert review_issue(report, data=data) is None
    with pytest.raises(ValueError):
        recommended(report, data, version=FROZEN + 1)


def test_non_overlapping_originals_have_to_include_the_selected_excerpt():
    data, report = current()
    data["messages"][1]["content"] = "refund now, approval missing"
    report["synthesis"]["evidence"] = [citation(1, "refund now")]
    report["engine_runs"]["agentdebugx"]["report"]["evidence"] = [citation(1, "refund now", None)]
    second = report["engine_runs"]["chief"]["report"]
    second["evidence"] = [dict(citation(1, "approval missing", None), start=12, end=28)]
    assert recommended(report, data, version=FROZEN)
    report["synthesis"]["evidence"] = [citation(1, "refund")]
    assert recommended(report, data, version=4)
    assert not recommended(report, data, version=5)


@pytest.mark.parametrize("single", [True, False])
def test_prior_constraint_requires_a_checked_pair_and_the_actual_snapshot(single):
    data, report = pair()
    if single:
        report = report["engine_runs"]["agentdebugx"]["report"]
    before = deepcopy(report)
    assert not recommended(report, data, version=1)
    assert recommended(report, data, version=2)
    assert recommended(report, data, version=FROZEN)
    assert report == before
    report["input_snapshot"] = {"messages": deepcopy(data["messages"])}
    report["input_snapshot"]["messages"][0]["content"] = "Permission granted."
    assert not recommended(report, data, version=FROZEN)
    del report["input_snapshot"]
    data["messages"][1]["judgable"] = False
    assert not recommended(report, data, version=FROZEN)


def test_constraint_is_not_a_receipt_and_may_not_be_spliced_or_seen_in_the_future():
    data, report = pair(source="original")
    assert not recommended(report, data, version=FROZEN)
    data, report = pair(basis=3)
    data["messages"][3]["role"] = "user"
    assert not recommended(report, data, version=FROZEN)
    data, report = pair()
    report["synthesis"]["evidence"][1]["engine"] = "chief"
    assert not recommended(report, data, version=FROZEN)
    data, report = pair()
    report["engine_runs"]["agentdebugx"]["report"]["evidence"][1]["end"] = 0
    assert recommended(report, data, version=6)
    assert not recommended(report, data, version=FROZEN)


def test_only_a_one_sided_later_disagreement_can_yield_to_a_checked_pair():
    data, report = pair(rival=True)
    assert not recommended(report, data, version=2)
    assert recommended(report, data, version=3)
    assert recommended(report, data, version=FROZEN)
    report["root_selection"]["candidates"] = [3]
    assert not recommended(report, data, version=FROZEN)
    report["root_selection"]["candidates"] = [1, 3]
    report["root_selection"]["original_step"] = 0
    assert not recommended(report, data, version=FROZEN)
    report["root_selection"]["original_step"] = 3
    report["evidence"].append(citation(2, "refunded", "support"))
    assert not recommended(report, data, version=FROZEN)


@pytest.mark.parametrize("code", ["possible_recovery", "later_failure", "incomplete_synthesis"])
def test_execution_risks_are_never_overridden(code):
    data, report = pair()
    report["attribution_check"]["notes"].append({"code": code})
    for version in range(FROZEN + 1):
        assert not recommended(report, data, version=version)


def test_counterfactual_requires_a_link_to_the_competing_event():
    data, report = pair(rival=True, source="causal", basis=2)
    assert not recommended(report, data, version=FROZEN)
    data, report = pair(rival=True, source="causal", basis=3)
    assert not recommended(report, data, version=3)
    assert recommended(report, data, version=4)
    data["messages"][3]["role"] = "tool"
    assert not recommended(report, data, version=FROZEN)


def test_grade_retains_failures_and_reports_both_directions_of_a_swap():
    data, report = pair()
    rows = {"a": predict(report, data, version=FROZEN), "b": predict(None, data, version=FROZEN),
            "c": dict(failed=False, step=1, baseline=True, candidate=False),
            "d": dict(failed=False, step=None, baseline=False, candidate=False)}
    metrics = grade(rows, dict(a=1, b=0, c=0, d=3))
    assert metrics["added_correct"] == metrics["removed_wrong"] == 1
    assert metrics["failed"] == metrics["unlocated"] == 1
    assert metrics["baseline"]["precision"] == 0
    assert metrics["candidate"]["recall"] == 1
    empty = grade({"b": rows["b"]}, {"b": 2})["candidate"]
    assert empty["precision"] is empty["recall"] is None
    with pytest.raises(ValueError):
        grade(rows, {"a": 1})
