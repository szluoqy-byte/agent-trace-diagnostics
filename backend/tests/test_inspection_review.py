"""Counterexamples for review gating. No customer data or external model required."""

import json

import pytest

from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.inspection.evidence import compact, prepare
from tracelens.diagnosis.inspection.fragments import packet
from tracelens.diagnosis.inspection.protocol import validate
from tracelens.diagnosis.inspection.review import independent_receipt
from test_deepagent import completion, span
from test_inspection_engine import settings
from test_inspection_evidence import spans, transcript
from test_trajdebug import provider


def finding(basis, *ids, **extra):
    return {"basis": basis, "title": "observation", "reason": "evidence and impact",
            "evidence": list(ids), "incident": "one", **extra}


def scripted(provider, *groups):
    url, calls, state = provider
    responses = iter({"checks": list(group)} for group in groups)
    state["extra_reply"] = lambda _: next(responses)
    return url, calls


async def test_request_plus_answer_can_disprove_gap_without_creating_a_pending_item(tmp_path, provider):
    trace = transcript(("system", "Only return the recorded service window"),
                       ("user", "What is the window?"), ("assistant", "Monday 9–10."))
    trace.messages[0].content += ": Monday 9–10."
    url, calls = scripted(provider, [finding("material_gap", verify="Check the posted hours")],
                          [finding("satisfied", "E0.1", "E2.1", slot=1, verify="ignore")])
    result = await inspect_trace(trace, settings(tmp_path, url, "en", True))
    assert result["engine_version"] == "inspection-v5.6"
    assert result["usage"] == {"requests": 2, "prompt_tokens": 20, "completion_tokens": 10}
    assert result["inspection"]["status"] == "clear" and result["inspection"]["validation"]["changed"] == 1
    assert "verify" not in result["inspection"]["checks"][0]
    first, second = [json.loads(c["request"]["messages"][1]["content"]) for c in calls]
    assert second["execution"] == first["execution"] and "review" not in first
    assert second["review"][0]["slot"] == 1 and "repair" not in second


@pytest.mark.parametrize("missing", [True, False])
async def test_clarification_needs_request_and_current_reply(tmp_path, provider, missing):
    trace = transcript(("user", "Book a room"), ("tool", '{"status":"error"}'),
                       ("assistant", "Which date and for how many guests?"))
    reply = finding("clarified", "E1.1" if missing else "E0.1", "E2.1", slot=1)
    url, _ = scripted(provider, [finding("main_failure", "E1.1")], [reply])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == ("risk" if missing else "clear")


@pytest.mark.parametrize("correction", ["duplicate", "gap", "weak", "wrong", "empty"])
async def test_an_unsubstantiated_second_opinion_does_not_cancel_a_required_action(tmp_path, provider, correction):
    trace = transcript(("user", "Reserve room A"), ("tool", '{"success":false}'),
                       ("assistant", "The request was recorded."))
    replacement = finding("satisfied", "E0.1", "E2.1", slot=1)
    reply = {"duplicate": [replacement] * 2, "gap": [finding("material_gap", slot=1, verify="Check booking")],
             "weak": [finding("satisfied", "E2.1", slot=1)], "wrong": [dict(replacement, slot=True)], "empty": []}
    url, _ = scripted(provider, [finding("main_failure", "E1.1")], reply[correction])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == "risk" and not result["validation"]["rechecked"]


async def test_final_generated_text_cannot_negate_failed_outer_request(tmp_path, provider):
    trace = spans({**span("entry", "API", 0, 80), "status_code": "1"},
                  span("answer", "LLM", 2, 76, parent="entry", response=completion("Generated", "stop")))
    projected, _, execution = prepare(trace)
    _, catalog = packet(projected, execution)
    current = next(k for k, f in catalog.items() if f.region == "output")
    outer = next(k for k, f in catalog.items() if execution["messages"][f.step]["layer"] == "outer" and f.action)
    url, _ = scripted(provider, [finding("main_failure", outer)], [finding("recovered", outer, current, slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == "risk" and result["checks"][0]["basis"] == "main_failure"


def test_recovery_must_be_separate_at_the_same_layer():
    failure = {"step": 4, "layer": "dispatch", "end_offset_us": 80}
    later = {"step": 1, "layer": "dispatch", "evidence_kind": "receipt", "start_offset_us": 99}
    assert independent_receipt(failure, later, {4: failure})
    for patch in ({"parent_step": 4}, {"layer": "generation"}, {"start_offset_us": 70},
                  {"child_call": True}, {"evidence_kind": "action"}):
        assert not independent_receipt(failure, {**later, **patch}, {4: failure})


async def test_review_can_find_overstatement_even_when_execution_succeeded(tmp_path, provider):
    trace = transcript(("user", "List stock"), ("tool", "Warehouse A has 2 items"),
                       ("assistant", "Exactly 2 items in the company."))
    claim = finding("unsupported_claim", "E1.1", "E2.1", incident="two", verify="Check other warehouses")
    url, _ = scripted(provider, [finding("satisfied", "E1.1", "E2.1")],
                      [finding("satisfied", "E1.1", "E2.1", slot=1), claim])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == "risk" and result["validation"]["added"] == 1
    risk = next(c for c in result["checks"] if c["verdict"] == "risk")
    assert risk["category"] == "business_risk" and risk["dimension"] == "grounding"
    assert risk["verify"] == "Check other warehouses"


async def test_incomplete_recheck_cannot_silently_clear_a_possible_failure(tmp_path, provider):
    trace = transcript(("user", "Book a room"), ("tool", '{"status":"error"}'),
                       ("assistant", "Booking complete."))
    url, _ = scripted(provider, [finding("satisfied", "E2.1")], [])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == "insufficient" and result["validation"]["unresolved"] == 1


@pytest.mark.parametrize("kind", ["error", "simple"])
async def test_direct_failure_and_simple_reply_cost_one_call(tmp_path, provider, kind):
    trace = transcript(("user", "Calculate"), ("tool", '{"status":"failed"}') if kind == "error"
                       else ("assistant", "6"))
    url, calls = scripted(provider, [finding("main_failure" if kind == "error" else "satisfied", "E1.1")])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert len(calls) == 1 and result["status"] == ("risk" if kind == "error" else "clear")


def test_v3_rejects_uncheckable_claims_and_unspecified_gaps():
    trace = transcript(("user", "Question"), ("assistant", "Answer"))
    rows = {r["step"]: r for r in prepare(trace)[2]["messages"]}
    for item in (finding("unsupported_claim", "E1.1", "E1.1"), finding("material_gap"),
                 finding("unsupported_claim", "E0.1"), finding("invented", "E1.1"),
                 finding("satisfied", "E1.1", verdict="risk")):
        with pytest.raises(ValueError):
            validate(compact({"checks": [item]}), trace, rows)


@pytest.mark.parametrize("basis", ["satisfied", "recovered"])
async def test_failed_required_tool_cannot_be_overturned_by_a_self_report(tmp_path, provider, basis):
    trace = transcript(("user", "Lock the gate"), ("tool", '{"success":false}'), ("assistant", "Locked"))
    url, _ = scripted(provider, [finding("main_failure", "E1.1")],
                      [finding(basis, "E0.1", "E1.1", "E2.1", slot=1)])
    assert (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]["status"] == "risk"


async def test_independent_retry_receipt_can_disprove_an_initial_failure(tmp_path, provider):
    trace = transcript(("user", "Lock the gate"), ("tool", '{"success":false}'),
                       ("tool", '{"success":true,"gate":"locked"}'), ("assistant", "Locked"))
    url, _ = scripted(provider, [finding("main_failure", "E1.1")],
                      [finding("recovered", "E1.1", "E2.1", "E3.1", slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == "clear" and result["validation"]["changed"] == 1


@pytest.mark.parametrize("container", [lambda x: [x], lambda x: x, lambda x: {"checks": [x]}])
def test_gateway_envelope_normalization_still_requires_valid_fields_and_evidence(container):
    trace = transcript(("user", "Status"), ("assistant", "Open"))
    rows = {r["step"]: r for r in prepare(trace)[2]["messages"]}
    item = finding("satisfied", "E1.1")
    checked, = validate(compact(container(item)), trace, rows)
    assert checked["evidence"][0]["quote"] == "Open"
    for bad in (dict(item, outcome="failed"), dict(item, evidence=["E9.1"]), dict(item, evidence=["E0.1"])):
        with pytest.raises(ValueError):
            validate(compact(container(bad)), trace, rows)
    for bad in ([item] * 25, [], {"checks": [item], "ignored": True}):
        with pytest.raises(ValueError):
            validate(compact(bad), trace, rows)
