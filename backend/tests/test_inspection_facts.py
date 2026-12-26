"""General regression cases. All trajectories and model responses here are synthetic."""

import json

import pytest

from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.inspection.evidence import compact, prepare
from tracelens.diagnosis.inspection.facts import observations
from tracelens.diagnosis.inspection.focus import REVIEW_BYTES, review_packet
from tracelens.diagnosis.inspection.fragments import packet
from tracelens.diagnosis.inspection.protocol import combine, resolve
from tracelens.diagnosis.inspection.review import apply_review, independent_receipt, review_input
from tracelens.trajectories.ingest import parse_upload
from test_deepagent import completion, span
from test_gdeclaw_archive import encode, event, packed
from test_inspection_engine import settings
from test_inspection_evidence import spans, transcript
from test_inspection_review import finding, scripted
from test_trajdebug import provider


def inspect_input(trace):
    projected, _, execution = prepare(trace)
    wire, catalog = packet(projected, execution)
    rows = {r["step"]: r for r in execution["messages"]}
    return projected, wire, rows, catalog, observations(projected, wire, rows, catalog)


def test_measure_complete_output_when_history_is_clipped():
    answer = "甲 乙🙂\nA\n\n[Output]\n丙"
    trace = spans(span("answer", "LLM", 11, 17, request={"messages": [
        {"role": "assistant", "content": "古" * 24000}, {"role": "user", "content": "Show the marker"},
    ]}, response=completion(answer, "stop")))
    _, wire, _, _, facts = inspect_input(trace)
    assert wire["coverage"]["limited"]
    assert facts["generated_reply_size"] == {"step": 0, "characters": len(answer), "han": 3,
                                             "nonspace": len("".join(answer.split()))}


@pytest.mark.parametrize("answer", ["hidden" * 4500, '{"role":"assistant","content":"OK"}', '[{"text":"OK"}]'])
def test_no_false_precision_for_incomplete_or_wrapped_text(answer):
    _, _, _, _, facts = inspect_input(transcript(("user", "Summarize"), ("assistant", answer)))
    assert "generated_reply_size" not in facts


async def test_size_is_not_a_judgment_about_a_file(tmp_path, provider):
    trace = transcript(("user", "Export 800 characters to a file."), ("tool", '{"characters":800}'),
                       ("assistant", "Saved."))
    answer = finding("satisfied", "E0.1", "E1.1", "E2.1")
    url, calls = scripted(provider, [answer], [dict(answer, slot=1)])
    result = await inspect_trace(trace, settings(tmp_path, url))
    for call in calls:
        data = json.loads(call["request"]["messages"][1]["content"])
        assert data["facts"]["generated_reply_size"]["characters"] == 6
    assert result["inspection"]["status"] == "clear"


def failed_parent():
    return spans({**span("root", "API", 0, 30), "status_code": "1"},
                 span("branch", "AGENT", 3, 55, parent="root", request={"message": "Get the timetable"}),
                 span("llm", "LLM", 7, 54, parent="branch", response=completion("Departure: 15:00", "stop")))


@pytest.mark.parametrize("language", ["en", "zh"])
async def test_generated_reply_and_parent_failure_get_specific_question_if_model_silent(tmp_path, provider, language):
    trace = failed_parent()
    _, _, rows, catalog, facts = inspect_input(trace)
    pair = facts["enclosing_request"]
    assert rows[catalog[pair["error"]].step]["layer"] == "outer"
    answer = finding("satisfied", pair["generated"])
    url, _ = scripted(provider, [answer], [dict(answer, slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url, language)))["inspection"]
    assert result["status"] == "insufficient"
    assert result["validation"]["delivery_gap_added"] == 1
    question, = [c for c in result["checks"] if c["basis"] == "material_gap"]
    assert question["verify"] and len(question["evidence"]) == 2
    assert "Departure" in question["evidence"][1]["quote"]
    assert "status" in question["evidence"][0]["quote"]


async def test_parent_fault_already_handled_gets_no_second_alert(tmp_path, provider):
    trace = failed_parent()
    pair = inspect_input(trace)[-1]["enclosing_request"]
    issue = finding("main_failure", pair["error"], pair["generated"])
    url, _ = scripted(provider, [issue], [dict(issue, slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == "risk" and len(result["checks"]) == 1
    assert "delivery_gap_added" not in result["validation"]


def test_unrelated_failure_and_different_operations_are_not_matched():
    trace = spans(span("parent", "AGENT", 0, 99, request={"message": "Show calendar"}),
                  {**span("other", "RPC", 2, 8, parent="parent"), "status_code": "1"},
                  span("reply", "LLM", 10, 88, parent="parent", response=completion("Free", "stop")))
    assert "enclosing_request" not in inspect_input(trace)[-1]
    failed = {"layer": "dispatch", "step": 10, "name": "archive", "span_kind": "SEND_MESSAGE"}
    later = {**failed, "step": 11, "evidence_kind": "receipt"}
    assert independent_receipt(failed, later, {10: failed, 11: later})
    assert not independent_receipt(failed, dict(later, name="publish"), {10: failed})
    assert not independent_receipt(failed, dict(later, span_kind="DELIVERY"), {10: failed})


def search_trace(reply, *, query=None, result=None):
    params = compact(query or {"query": "robin", "region": "west", "filter": "current", "limit": 4})
    records = [
        {"type": "session.header", "seq": 0, "root_session_id": "scope", "root_agent_id": "orchestrator"},
        event("trace.started", 1, {"input": [{"role": "user", "content": "Find bird sightings"}]}),
        event("model.call.started", 2, {"model": "m", "messages": []}, call="call"),
        event("model.call.completed", 3, {"response": {"content": [
            {"type": "tool_call", "id": "lookup", "name": "search", "input": params}]}}, call="call"),
        event("tool.queued", 4, {"tool_call_id": "lookup", "tool_name": "search", "input": params}),
        event("tool.completed", 5, {"tool_call_id": "lookup", "tool_name": "search", "response": {"result": result or []}}),
        event("message.observed", 6, {"message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "No robin anywhere?"},
            {"type": "text", "text": reply}]}}),
        event("trace.completed", 7, {"messages": [{"message_event_id": "event-6"}], "status": "completed"}),
    ]
    trace, = parse_upload(packed([("run/events_test.jsonl", b"\n".join(map(encode, records)))]),
                          "sample.zip", workbench=True)
    return trace


def test_scoped_arguments_resolved_from_projection_and_reasoning_not_a_public_claim():
    trace, _, rows, catalog, facts = inspect_input(search_trace("There are no robin sightings anywhere."))
    link, = facts["scope_comparisons"]
    assert link["call_step"] == 4 and link["receipt_steps"] == [5]
    assert catalog[link["parameters"]].step == rows[4]["arguments_step"] == 3
    assert catalog[link["claim"]].region == "output"
    internal = next(key for key, f in catalog.items() if f.region == "reasoning")
    with pytest.raises(ValueError):
        resolve(finding("satisfied", internal), trace, rows, catalog)
    for reply in ("The western sample returned zero matches.", "No osprey anywhere."):
        assert "scope_comparisons" not in inspect_input(search_trace(reply))[-1]


async def test_scoped_lookup_alone_cannot_create_a_risk(tmp_path, provider):
    trace = search_trace("No robin sightings in the western sample of four.")
    link, = inspect_input(trace)[-1]["scope_comparisons"]
    answer = finding("satisfied", link["claim"], link["parameters"])
    url, calls = scripted(provider, [answer], [dict(answer, slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url, "en")))["inspection"]
    assert len(calls) == 2 and result["status"] == "clear"
    assert len(result["checks"]) == 1


def test_focus_preserves_witnesses_and_rejects_a_real_but_omitted_id():
    records = [("system", "Only aggregate paid orders."), ("user", "Summarize orders.")]
    records.extend(("tool", "warehouse " + str(i) + " ok " * 1300) for i in range(13))
    records.extend([("tool", '{"success":false}'), ("assistant", "Some results unavailable.")])
    trace, wire, rows, catalog, facts = inspect_input(transcript(*records))
    original = finding("main_failure", "E2.1", "E15.1", "E16.1")
    accepted = {1: resolve(original, trace, rows, catalog)}
    proposals = review_input(accepted, rows, catalog, wire["coverage"])
    subset, visible = review_packet(wire, catalog, rows, facts, proposals)
    assert len(compact(subset).encode()) <= REVIEW_BYTES < len(compact(wire).encode())
    assert subset["review_subset"] and "review_subset" not in wire
    assert set(visible) == {p["id"] for row in subset["messages"] for p in row["parts"]}
    assert {"E0.1", "E1.1", *original["evidence"]} <= set(visible)
    assert all(catalog[k] == f for k, f in visible.items())
    hidden = next(iter(catalog.keys() - visible.keys()))
    replacement = finding("recovered", "E15.1", hidden, "E16.1", slot=1)
    stats, _ = apply_review(compact([replacement]), proposals, accepted, trace, rows, visible)
    assert not stats["rechecked"] and accepted[1]["basis"] == "main_failure"


def test_two_labels_for_one_interruption_merge_but_separate_errors_remain():
    trace, _, rows, catalog, _ = inspect_input(transcript(("user", "Reserve both rooms"),
        ("tool", '{"success":false,"room":"west"}'), ("tool", '{"success":false,"room":"east"}'),
        ("assistant", "Could not complete reservations.")))
    items = [finding("main_failure", "E1.1", "E3.1"), finding("main_failure", "E0.1", "E1.1", "E3.1",
             incident="new", title="Same reservation failed"), finding("main_failure", "E2.1", "E3.1", title="Other")]
    checks = combine({i: resolve(item, trace, rows, catalog) for i, item in enumerate(items)}, rows)
    assert len(checks) == 2 and checks[0]["merged_count"] == 2
    assert len(checks[0]["evidence"]) == 3 and checks[1]["title"] == "Other"


@pytest.mark.parametrize("payload,expected", [('{"output":[]}', 1), ("<result> </result>", 1),
                                               ('{"output":"partial"}', 2)])
def test_empty_payload_and_result_assertion_are_one_review_unit(payload, expected):
    trace, _, rows, catalog, _ = inspect_input(transcript(("user", "Send the report"), ("tool", payload),
                                                         ("assistant", "Analysis complete.")))
    left = resolve(finding("delivery_gap", "E0.1", "E1.1"), trace, rows, catalog)
    right = resolve(finding("unsupported_claim", "E1.1", "E2.1", incident="other"), trace, rows, catalog)
    assert len(combine({1: left, 2: right}, rows)) == expected


def test_reviewer_cannot_overwrite_a_failure_with_an_unrelated_finding():
    trace, _, rows, catalog, _ = inspect_input(transcript(("user", "Sync both folders"),
        ("tool", '{"success":false}'), ("tool", "Another operation failed")))
    accepted = {1: resolve(finding("main_failure", "E1.1"), trace, rows, catalog)}
    replacement = finding("delivery_gap", "E2.1", slot=1, incident="other")
    stats, _ = apply_review(compact([replacement]), [{"slot": 1}], accepted, trace, rows, catalog)
    assert stats["added"] == 1 and not stats["rechecked"]
    assert [r["basis"] for r in accepted.values()] == ["main_failure", "delivery_gap"]


@pytest.mark.parametrize("target,expected", [("front desk", "clear"), ("break room", "insufficient")])
async def test_independent_success_must_match_the_failed_request_target(tmp_path, provider, target, expected):
    trace = spans({**span("send", "API", 0, 20, request={"recipient": "front desk"}), "status_code": "1"},
                  span("answer", "LLM", 2, 19, parent="send", response=completion("Ticket ready", "stop")),
                  span("again", "API", 40, 52, request={"recipient": target}, response={"received": True}))
    trace.outcome = "unknown"
    _, _, rows, catalog, facts = inspect_input(trace)
    pair = facts["enclosing_request"]
    success = next(k for k, p in catalog.items() if p.region == "output" and rows[p.step]["layer"] == "outer")
    answer = finding("recovered", pair["error"], pair["generated"], success)
    url, _ = scripted(provider, [answer], [dict(answer, slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert result["status"] == expected
    assert [c["basis"] for c in result["checks"]] == ["recovered" if expected == "clear" else "material_gap"]


def test_receipt_must_cite_actual_output_not_header_or_input():
    trace = spans(span("entry", "API", 0, 100, request={"recipient": "south"}, response={"received": True}))
    projected, _, rows, catalog, _ = inspect_input(trace)
    header = next(k for k, p in catalog.items() if p.region == "record")
    with pytest.raises(ValueError, match="cite_current_result"):
        resolve(finding("satisfied", header), projected, rows, catalog)
    receipt = next(k for k, p in catalog.items() if p.region == "output")
    item = resolve(finding("satisfied", receipt), projected, rows, catalog)
    assert "received" in item["evidence"][0]["quote"]


def followed_call(*, duplicate=False, role="tool", missing="null", return_id="unique"):
    request = {"role": "user", "content": "Find departure time from the latest reservation"}
    calls = [{"id": "unique", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]
    if duplicate:
        calls *= 2
    previous = {"role": "assistant", "content": "Checking", "tool_calls": calls}
    response = {"role": role, "tool_call_id": return_id, "content": missing}
    return spans(span("agent", "AGENT", 0, 65, request={"message": request["content"]}),
                 span("first", "LLM", 2, 18, parent="agent", request={"messages": [request]},
                      response=completion("Checking", "tool_calls", tool_calls=calls)),
                 {**span("next", "LLM", 22, 61, parent="agent", request={"messages": [request, previous, response]}),
                  "status_code": "1"})


def test_link_empty_return_only_to_a_unique_visible_action_without_promoting_context():
    trace, _, rows, catalog, facts = inspect_input(followed_call())
    pair, = facts["empty_results"]
    context = pair["context_return"]
    assert catalog[context].region == "tool_context" and not catalog[context].action
    assert catalog[pair["requested"]].action
    with pytest.raises(ValueError, match="missing_current_action"):
        resolve(finding("main_failure", context), trace, rows, catalog)
    for options in (dict(duplicate=True), dict(role="user"), dict(return_id="different"), dict(missing="0"),
                    dict(missing="false"), dict(missing="tool: tool_call_id: unique\nnull")):
        assert "empty_results" not in inspect_input(followed_call(**options))[-1]


async def test_review_of_missing_prerequisite_keeps_both_sides(tmp_path, provider):
    trace = followed_call(missing="[]")
    _, _, _, catalog, facts = inspect_input(trace)
    pair, = facts["empty_results"]
    failure = next(key for key, f in catalog.items() if f.action and f.step == catalog[pair["context_return"]].step)
    first = finding("main_failure", failure)
    second = finding("main_failure", failure, pair["requested"], pair["context_return"], slot=1)
    url, calls = scripted(provider, [first], [second])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert len(calls) == 2 and result["status"] == "risk"
    assert all("empty_results" in call["request"]["messages"][0]["content"] for call in calls)
    assert len(result["checks"][0]["evidence"]) == 3


async def test_empty_query_is_not_a_failure_or_evidence_of_nonexistence(tmp_path, provider):
    trace = transcript(("user", "List this week's reservations"), ("tool", '{"rows": [],"status":"ok"}'),
                       ("assistant", "This query returned no reservations for this week."))
    assert inspect_input(trace)[-1]["empty_results"] == [{"empty_field": "E1.1"}]
    answer = finding("satisfied", "E1.1", "E2.1")
    url, _ = scripted(provider, [answer], [dict(answer, slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url, "en")))["inspection"]
    assert result["status"] == "clear"
    trace.messages[1].content = '{"rows":[{"labels":[],"values":[]}],"status":"ok"}'
    assert not inspect_input(trace)[-1].get("empty_results")


def test_empty_handoff_and_asserted_success_merge_even_if_labeled_execution_failure():
    trace, _, rows, catalog, _ = inspect_input(transcript(("user", "Forward inspection results"),
        ("tool", '{"success":true,"response":null}'), ("assistant", "Inspections completed.")))
    failure = resolve(finding("main_failure", "E0.1", "E1.1", "E2.1"), trace, rows, catalog)
    claim = resolve(finding("unsupported_claim", "E1.1", "E2.1", incident="other", reason="No results shown"),
                    trace, rows, catalog)
    merged, = combine({1: failure, 2: claim}, rows)
    assert merged["merged_count"] == 2 and "No results shown" in merged["reason"]
    assert len(merged["evidence"]) == 3


@pytest.mark.parametrize("start,owner,linked", [(65, "agent", True), (45, "agent", False), (65, None, False)])
def test_empty_fields_only_link_to_later_explanations_by_the_same_owner(start, owner, linked):
    from tracelens.trajectories.models import AdapterSource, CapturedCall

    trace = transcript(("user", "List direct flights"), ("assistant", "Look up flights."),
                       ("tool", '{"matches":[]}'), ("assistant", "No flights exist."))
    trace.adapter_source = AdapterSource(calls=[
        CapturedCall(span_id="agent", kind="AGENT", title="coordinator", steps=[0]),
        CapturedCall(span_id="query", kind="LLM", title="find", parent_id="agent", steps=[1],
                     start_offset_us=12, end_offset_us=60, finish_reason="tool_calls"),
        CapturedCall(span_id="table", kind="TOOL", title="search", parent_id="query", steps=[2],
                     start_offset_us=26, end_offset_us=55),
        CapturedCall(span_id="reply", kind="LLM", title="answer", parent_id=owner, steps=[3],
                     start_offset_us=start, end_offset_us=87),
    ])
    pair, = inspect_input(trace)[-1]["empty_results"]
    assert pair["empty_field"] == "E2.1"
    assert pair.get("next_statement") == ("E3.1" if linked else None)
