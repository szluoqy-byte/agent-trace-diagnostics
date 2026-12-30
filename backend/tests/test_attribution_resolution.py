"""Review a frozen synthesis, with paired examples that differ only in execution evidence."""

from copy import deepcopy
import json

import pytest

from test_conclusion_status import citation, current
from test_deepagent import export, span
from test_review_evidence import delegation
from tracelens.diagnosis.reporting import synthesis_lines
from tracelens.diagnosis.review_policy import review_decision, reviewed_report
from tracelens.trajectories.ingest import parse_upload


def snapshot(spans):
    trace, = parse_upload(json.dumps(export([{**s, "status_code": 1} for s in spans])).encode(), "execution.json")
    trace.outcome = "failed"
    indexes = {m.source_step.split(":")[0]: m.step for m in trace.messages}
    return trace.model_dump(), indexes


def ref(data, step, text, role="candidate"):
    start = data["messages"][step]["content"].index(text)
    return {**citation(step, text, role), "start": start, "end": start + len(text)}


def comparison(chosen, rival, third=None):
    _, report = current()
    report["comparison"]["state"] = "different"
    report["synthesis"].update(critical_step=chosen["step"], evidence=[chosen], route="local")
    for run, excerpt in zip(report["engine_runs"].values(), (chosen, rival, third or chosen), strict=True):
        member = run.get("report") or report
        member["attribution"]["critical_step"] = excerpt["step"]
        member["evidence"] = [excerpt]
    return report


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("change", [{}, {"result": "<task_result>done</task_result>"},
                                    {"target": "other"}, {"parent": "second"}, {"call_id": "unrelated"}])
def test_only_a_verified_empty_handoff_connects_the_interruption_and_final_answer(reverse, change):
    trace, _, output = delegation(**change)
    data, at = snapshot(trace.deepagent.spans)
    a = ref(data, at["abort"], "[Finish reason]\naborted")
    b = ref(data, at["reply"], output)
    report = comparison(b, a) if reverse else comparison(a, b)
    before = deepcopy(report)
    projected, status, notes = reviewed_report({"status": "completed", "result": report}, [], data)
    assert before == report
    saved = projected["synthesis"]
    assert saved["critical_step"] == report["synthesis"]["critical_step"]
    assert saved["diagnosis"] == report["synthesis"]["diagnosis"]
    if change:
        assert status is None and notes[0]["code"] == "different"
        assert "attribution_basis" not in saved
    else:
        assert status == "waived" and not notes
        basis = saved["attribution_basis"]
        assert basis["factors"][0]["step"] == (a if reverse else b)["step"]
        assert "判断依据" in "\n".join(synthesis_lines(saved, None))


@pytest.mark.parametrize("change", ["none", "missing", "offset", "compressed", "different_error", "later"])
def test_two_failed_calls_require_the_actual_handoff_and_a_terminal_interruption(change):
    trace, _, _ = delegation()
    spans = trace.deepagent.spans
    error = "access denied" if change == "different_error" else "stream aborted"
    reply = next(s for s in spans if s["span_id"] == "reply")
    reply.update(span_output="null", attributes={"error": error})
    if change == "later":
        spans.append(span("retry", "LLM", 41, 42, parent="second", request={"messages": []}))
    data, at = snapshot(spans)
    report = comparison(ref(data, at["worker"], "[Error]\naborted"), ref(data, at["reply"], error))
    support = ref(data, at["reply"], "<task_result>\n\n</task_result>", "support")
    if change == "offset":
        support["start"] += 1
    if change == "compressed":
        support["source_kind"] = "compressed"
    if change != "missing":
        report["synthesis"]["evidence"].append(support)
    assessment = review_decision(report, data=data)
    assert assessment.issue == (None if change == "none" else "different")


@pytest.mark.parametrize("change", ["none", "input", "status", "different_error", "unlinked", "ambiguous"])
def test_gateway_and_exact_retry_need_a_unique_failed_upstream_call(change):
    spans = [span("step", "STEP", 0, 30)]
    for i in range(2):
        query = "new" if i and change == "input" else "same"
        error = "other fault" if i and change == "different_error" else "service unavailable"
        spans.extend([
            {**span(f"call{i}", "LLM", 1 + 10*i, 8 + 10*i, parent="step",
                    request={"messages": [{"role": "user", "content": query}]}),
             "attributes": {"error": {"message": error, "source": "upstream"}}},
            {**span(f"gateway{i}", "LLM_GATEWAY", 2 + 10*i, 7 + 10*i, parent=f"call{i}"),
             "attributes": {"http.status_code": 502 if i and change == "status" else 503}},
        ])
    if change == "ambiguous":
        spans.append({**spans[2], "span_id": "second_gateway"})
    data, at = snapshot(spans)
    report = comparison(ref(data, at["gateway0"], '"http.status_code": 503'),
                        ref(data, at["call0"], "service unavailable"), ref(data, at["call1"], error))
    if change != "unlinked":
        report["synthesis"]["evidence"].append(ref(data, at["call0"], "service unavailable", "support"))
    assessment = review_decision(report, data=data)
    if change == "none":
        assert assessment.issue is None and "503" in assessment.basis["reason"]
        assert {f["step"] for f in assessment.basis["factors"]} == {at["call0"], at["call1"]}
    else:
        assert assessment.issue == "different"
        assert at["call1"] in assessment.risks[0].steps


@pytest.mark.parametrize("change", ["none", "duplicate", "other", "unresolved", "success", "later"])
def test_receipt_cannot_silence_other_explanations_or_later_failure(change):
    data, _ = current()
    messages = data["messages"]
    request = json.dumps({"tool_calls": [{"id": "call-7", "function": {"name": "submit"}}]})
    result = json.dumps({"tool_call_id": "call-9" if change == "other" else "call-7", "success": change == "success"})
    messages[1].update(role="assistant", content=request)
    messages[2].update(role="tool", content=result)
    if change == "duplicate":
        messages[0].update(role="assistant", content=request)
    if change == "later":
        messages[3].update(role="tool", content='{"error":"dispatch timeout"}')
    third = citation(3, messages[3]["content"]) if change == "unresolved" else None
    report = comparison(citation(1, request), citation(2, result), third)
    assessment = review_decision(report, data=data)
    assert assessment.issue == {"none": None, "later": "later_failure", "other": "later_failure"}.get(change, "different")
    if change == "unresolved":
        assert assessment.risks[0].steps == (1, 3)
        assert assessment.basis["factors"][0]["step"] == 2
