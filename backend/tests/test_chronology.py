"""A later decision must account for every earlier distinct candidate."""

import json

import pytest

from test_review_policy import diagnosis
from test_synthesis import answer_data, engine_reports, COMPARISON
from test_trajdebug import pipeline_trace, provider
from tracelens.config import Settings
from tracelens.diagnosis.reporting import markdown_report
from tracelens.diagnosis.review_policy import review_issue, review_reasons
from tracelens.diagnosis.synthesis import (
    SynthesisAnswer, collect_candidates, ground_answer, project_synthesis, review_target, synthesize,
)


def exception(candidate_id="E1", kind="independent", **fields):
    return {"kind": kind, "candidate_id": candidate_id, "reason": "此后的回复另行捏造了审批记录。", **fields}


def answer(exceptions):
    data = answer_data()
    data["assessments"]["agentdebugx"]["support"] = "low"
    data["assessments"]["chief"]["support"] = "high"
    data["recommendation"]["exceptions"] = exceptions
    return data


def resolve(data, third_step=None, *, chronological=True, state="different"):
    reports = engine_reports()
    if third_step is not None:
        reports["trajdebug"] = {"attribution": {"critical_step": third_step}}
        data["assessments"]["trajdebug"] = {"support": "low", "reason": "背景"}
    comparison = {**COMPARISON, "engines": list(reports), "state": state}
    candidates, evidence = collect_candidates(pipeline_trace(), reports, dict.fromkeys(reports, []))
    result = ground_answer(SynthesisAnswer.model_validate(data), candidates, evidence, comparison,
                           chronological=chronological)
    report = {**reports["agentdebugx"], "comparison": comparison, "synthesis": {"status": "completed", **result},
              "engine_runs": {name: {"status": "completed", "report": r} for name, r in reports.items()}}
    assert project_synthesis(report, step_count=4)["synthesis"] == report["synthesis"]
    assert review_target(report, step_count=4)[0]["critical_step"] == result["critical_step"]
    return result


@pytest.mark.parametrize("exclusions", [
    [], None, "E1", [None], [exception(kind="later")], [exception("unknown")],
    [exception("E2")], [exception("E4")], [exception(), exception()],
    [exception(kind="repaired")], [exception(kind="repaired", repair_id="E2")],
    [exception(kind="repaired", repair_id="missing")], [exception(reason=" ")],
])
def test_absent_or_unverifiable_exceptions_do_not_move_the_selected_step(exclusions):
    result = resolve(answer(exclusions))
    assert result["critical_step"] == 1 and result["preferred_engine"] == "agentdebugx"
    assert result["chronology"] == {"first_step": 1, "exceptions": []}
    assert result["tie_break"] is None
    assert result["diagnosis"]["root_cause"] == answer_data()["causes"]["1"]["root_cause"]


@pytest.mark.parametrize("exc", [
    exception(), exception(kind="unrelated"), exception(kind="repaired", repair_id="E3"),
])
def test_later_step_needs_verified_support_and_a_grounded_chain(exc):
    result = resolve(answer([exc]), state="incomplete")
    assert result["critical_step"] == 3 and result["preferred_engine"] == "chief"
    assert result["diagnosis"]["root_cause"] == answer_data()["causes"]["3"]["root_cause"]
    record, = result["chronology"]["exceptions"]
    assert record["step"] == 1 and record["kind"] == exc["kind"]
    if exc["kind"] == "repaired":
        assert record["repair_step"] == 2
        assert any(ref["step"] == 2 for ref in result["evidence"])


@pytest.mark.parametrize("invalid", ["high_earlier", "weak_later", "no_support", "unbound_chain", "wrong_anchor"])
def test_unsubstantiated_later_choice_keeps_earlier_step(invalid):
    data = answer([exception()])
    if invalid == "high_earlier":
        data["assessments"]["agentdebugx"]["support"] = "high"
    elif invalid == "weak_later":
        data["assessments"]["chief"]["support"] = "medium"
    elif invalid == "no_support":
        data["evidence_ids"] = ["E1"]
    elif invalid == "unbound_chain":
        data["causes"]["3"]["causal_chain"][0]["evidence_id"] = "E3"
    else:
        data["recommendation"]["evidence_ids"] = ["E3"]
    result = resolve(data)
    assert result["critical_step"] == 1 and result["chronology"]["exceptions"] == []


def test_exceptions_must_cover_distinct_steps_once_including_step_zero():
    assert resolve(answer([exception()]), third_step=1)["critical_step"] == 3
    assert resolve(answer([]), third_step=3)["critical_step"] == 1
    assert resolve(answer([exception()]), third_step=0)["critical_step"] == 0
    assert resolve(answer([exception(), exception()]), third_step=0)["critical_step"] == 0
    result = resolve(answer([exception(), exception("E6")]), third_step=0)
    assert result["critical_step"] == 3
    assert [r["step"] for r in result["chronology"]["exceptions"]] == [0, 1]


def test_missing_early_chain_keeps_symptom_without_copying_the_later_explanation():
    data = answer([])
    data["causes"]["1"] = None
    result = resolve(data)
    assert result["critical_step"] == 1 and result["diagnosis"] == {"symptom": data["symptom"]}
    assert resolve(data, chronological=False)["critical_step"] == 3


def test_high_support_for_a_different_step_cannot_waive_the_selected_one():
    report = diagnosis("HL", (1, 3))
    s = report["synthesis"]
    s["chronology"] = {"first_step": 1, "exceptions": []}
    s["assessments"]["agentdebugx"]["support"] = "low"
    s["assessments"]["chief"]["support"] = "high"
    assert review_issue(report) == "weak_selected_step"
    assert review_reasons(report)[0]["code"] == "weak_selected_step"


@pytest.mark.parametrize("repaired", [True, False])
def test_report_explains_the_decision_in_engine_comparison(repaired):
    exc = exception(kind="repaired", repair_id="E3")
    synthesis = resolve(answer([exc] if repaired else []))
    reports = engine_reports()
    report = {**reports["agentdebugx"], "comparison": COMPARISON, "synthesis": {"status": "completed", **synthesis},
              "engine_runs": {name: {"status": "completed", "report": r} for name, r in reports.items()}}
    text = markdown_report({"title": "审批核对"}, {"result": report}, [])
    summary, comparison = text.split("## 双路诊断对照")
    message = "修复步骤 #2" if repaired else "保留最早候选 #1"
    assert message in comparison and message not in summary


@pytest.mark.parametrize("language", ["zh", "en"])
async def test_ordered_prompt_and_decision_in_one_request(language, tmp_path, provider):
    endpoint, requests, state = provider
    state["extra_reply"] = lambda _: answer([exception()])
    settings = Settings(data_dir=tmp_path, base_url=endpoint, model="fixture", prompt_language=language)
    reports = engine_reports()
    result = await synthesize(pipeline_trace(), reports, dict.fromkeys(reports, []), settings, COMPARISON)
    assert len(requests) == 1 and result["critical_step"] == 3 and result["tie_break"] is None
    system, user = (m["content"] for m in requests[0]["request"]["messages"])
    assert "repair_id" in system and "independent" in system
    assert json.loads(system.splitlines()[-1])["recommendation"]["exceptions"] == []
    assert [r["step"] for r in json.loads(user)["candidate_steps"]] == [1, 3]
