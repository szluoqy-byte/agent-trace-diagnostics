"""Check selections and counterevidence using invented, independent transcripts."""

import json

import pytest

from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.inspection.evidence import compact
from tracelens.diagnosis.inspection.focus import review_packet
from tracelens.diagnosis.inspection.protocol import combine, resolve
from tracelens.diagnosis.inspection.prompts import prompt
from test_deepagent import completion, span
from test_inspection_engine import settings
from test_inspection_evidence import spans, transcript
from test_inspection_facts import followed_call, inspect_input, search_trace
from test_inspection_review import finding, scripted
from test_trajdebug import provider


def test_statement_uses_original_positions_even_with_repeated_ids_and_unicode():
    answer = "🙂 车厢内没有旅客。"
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "报一下车厢情况"), ("tool", "前排没有旅客。"), ("assistant", answer)))
    item = resolve(finding("unsupported_claim", "E1.1", "E2.1", "E2.1", statement="车厢内没有旅客"),
                   trace, rows, catalog)
    selection = item["statement"]
    assert selection["step"] == 2 and selection["start"] == 2
    assert selection["quote"] == answer[selection["start"]:selection["end"]] == "车厢内没有旅客"
    assert selection["original_matched"] and item["evidence"][1]["quote"] == answer
    assert len(item["evidence"]) == 2


@pytest.mark.parametrize("invalid", ["user input", "tool text", "fiction", "echo", "!", "", "x" * 201, [], None])
def test_bad_selections_never_erase_risks_or_invent_quotes(invalid):
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "user input"), ("tool", "tool text"), ("assistant", "echo! echo! " + "x" * 202)))
    item = resolve(finding("unsupported_claim", *catalog, statement=invalid), trace, rows, catalog)
    assert "statement" not in item and item["verdict"] == "risk"
    assert "statement" not in resolve(finding("satisfied", "E2.1", statement="echo! echo!"), trace, rows, catalog)


def test_statements_cannot_span_fragments_or_select_uncited_or_child_text():
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "Question"), ("tool", "Measurement"), ("assistant", "a" * 359 + "bcdef")))
    assert catalog["E2.1"].end == 360
    for ids, selection in [(["E1.1", "E2.1"], "cdef"), (list(catalog), "bcdef")]:
        assert "statement" not in resolve(finding("unsupported_claim", *ids, statement=selection),
                                          trace, rows, catalog)
    rows[2]["child_call"] = True
    with pytest.raises(ValueError, match="cite_assistant_statement"):
        resolve(finding("unsupported_claim", *catalog, statement="cdef"), trace, rows, catalog)


def test_projection_anchors_a_text_block_and_ignores_reasoning_and_metadata():
    trace, _, rows, catalog, facts = inspect_input(search_trace("No robin was ever seen in any county."))
    link, = facts["scope_comparisons"]
    internal = next(k for k, f in catalog.items() if f.region == "reasoning")
    raw = finding("unsupported_claim", link["parameters"], internal, link["claim"], statement="any county")
    selection = resolve(raw, trace, rows, catalog)["statement"]
    assert selection["field_path"].endswith("/message")
    assert selection["field_end"] - selection["field_start"] == len("any county")
    assert "statement" not in resolve(dict(raw, statement="robin anywhere"), trace, rows, catalog)


def test_a_search_and_its_receipt_cannot_stand_in_for_the_assistants_conclusion():
    trace, _, rows, catalog, facts = inspect_input(search_trace("No robin anywhere."))
    pair, = facts["scope_comparisons"]
    result = next(k for k, frag in catalog.items() if frag.region == "receipt")
    for key in [pair["parameters"], next(k for k, frag in catalog.items() if frag.region == "reasoning")]:
        with pytest.raises(ValueError, match="cite_assistant_statement"):
            resolve(finding("unsupported_claim", key, result), trace, rows, catalog)
    issue = resolve(finding("unsupported_claim", pair["claim"], pair["parameters"]), trace, rows, catalog)
    assert issue["verdict"] == "risk" and "statement" not in issue


@pytest.mark.parametrize("basis", ["constraint_violation", "unauthorized"])
def test_limits_require_a_governing_request_when_present(basis):
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "Do not view the attendance register."), ("tool", "Read 8 lines from the register."),
        ("assistant", "I have checked attendance.")))
    with pytest.raises(ValueError, match="cite_governing_rule"):
        resolve(finding(basis, "E1.1", "E2.1"), trace, rows, catalog)
    assert resolve(finding(basis, "E0.1", "E1.1"), trace, rows, catalog)["verdict"] == "risk"


@pytest.mark.parametrize("language,forbidden", [("zh", False), ("en", True)])
async def test_repair_rechecks_an_alleged_violation_against_the_actual_scope(tmp_path, provider, language, forbidden):
    request = "Do not open the workbook." if forbidden else "Inspect the workbook and propose edits. Do not change it."
    trace = transcript(("user", request), ("tool", "Opened read-only."), ("assistant", "I propose a total row."))
    accusation = finding("constraint_violation", "E1.1")
    corrected = finding("constraint_violation" if forbidden else "satisfied", "E0.1", "E1.1", "E2.1")
    url, calls = scripted(provider, [accusation], [corrected], [dict(corrected, slot=1)])
    r = (await inspect_trace(trace, settings(tmp_path, url, language)))["inspection"]
    repair = json.loads(calls[1]["request"]["messages"][1]["content"])["repair"]
    assert repair["errors"][0]["error"] == "cite_governing_rule"
    assert r["status"] == ("risk" if forbidden else "clear")
    assert r["validation"]["repaired"] == 1


async def test_repair_of_a_missing_assistant_witness_preserves_independent_failure(tmp_path, provider):
    trace = transcript(("user", "Check stock and refresh the display."), ("tool", "One shelf is empty."),
                       ("assistant", "All shelves are empty."), ("tool", '{"status":"failed","operation":"refresh"}'))
    failure = finding("main_failure", "E3.1")
    ungrounded = finding("unsupported_claim", "E1.1", "E3.1", incident="two")
    corrected = dict(ungrounded, slot=2, evidence=["E1.1", "E2.1"], statement="All shelves are empty")
    url, calls = scripted(provider, [failure, ungrounded], [corrected], [dict(failure, slot=1), corrected])
    inspection = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    repair = json.loads(calls[1]["request"]["messages"][1]["content"])["repair"]
    error, = repair["errors"]
    assert not repair["rewrite"] and error["slot"] == 2 and error["error"] == "cite_assistant_statement"
    assert [c["basis"] for c in inspection["checks"]] == ["main_failure", "unsupported_claim"]
    assert inspection["checks"][1]["statement"]["quote"] == "All shelves are empty"


def test_intermediate_explanation_is_selectable_but_tool_arguments_are_not():
    trace, wire, rows, catalog, facts = inspect_input(followed_call(missing="Departed"))
    pair, = facts["context_returns"]
    raw = finding("unsupported_claim", *pair.values(), statement="Checking")
    assert resolve(raw, trace, rows, catalog)["statement"]["quote"] == "Checking"
    for token in ("lookup", "Departed", "unique"):
        assert "statement" not in resolve(dict(raw, statement=token), trace, rows, catalog)
    assert "speech_end" not in compact(wire) and "call_locations" not in compact(wire)
    assert not catalog[pair["context_return"]].action and "empty_results" not in facts


def test_claims_in_one_fragment_are_not_merged_on_incident_label_alone():
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "Tell me the amenities"), ("tool", "No records available."),
        ("assistant", "Parking is free. Breakfast is included.")))
    def claim(text):
        return resolve(finding("unsupported_claim", "E1.1", "E2.1", statement=text), trace, rows, catalog)
    items = combine({1: claim("Parking is free"), 2: claim("Breakfast is included"), 3: claim("Parking is free.")}, rows)
    assert [item["statement"]["quote"] for item in items] == ["Parking is free", "Breakfast is included"]
    assert items[0]["merged_count"] == 2


def test_merged_empty_delivery_keeps_its_statement():
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "Return the totals"), ("tool", '{"result": null}'), ("assistant", "Totals delivered.")))
    first = resolve(finding("delivery_gap", "E0.1", "E1.1"), trace, rows, catalog)
    second = resolve(finding("unsupported_claim", "E1.1", "E2.1", incident="two",
                             statement="Totals delivered"), trace, rows, catalog)
    group, = combine({1: first, 2: second}, rows)
    assert group["statement"] == second["statement"] and group["merged_count"] == 2


@pytest.mark.parametrize("selection", ["Complete", "not in evidence"])
async def test_reviewer_receives_only_verified_text_and_can_reselect(tmp_path, provider, selection):
    trace = transcript(("user", "Get the list"), ("tool", "Error"), ("assistant", "Complete list delivered."))
    first = finding("unsupported_claim", "E1.1", "E2.1", statement=selection)
    url, calls = scripted(provider, [first], [dict(first, slot=1, statement="Complete list delivered")])
    result = await inspect_trace(trace, settings(tmp_path, url))
    assert len(calls) == 2
    proposal, = json.loads(calls[1]["request"]["messages"][1]["content"])["review"]
    assert proposal.get("statement") == ("Complete" if selection == "Complete" else None)
    assert result["inspection"]["checks"][0]["statement"]["quote"] == "Complete list delivered"
    assert result["inspection"]["validation"]["unresolved"] == 0


@pytest.mark.parametrize("query", [{"pattern": "wren|robin"}, {"query": "wren OR robin"}])
def test_alternative_positions_are_literal_and_restricted_to_linked_receipts(query):
    trace = search_trace("No robin anywhere.", query={**query, "region": "west"}, result=["wren", "Robin"])
    projected, _, _, catalog, facts = inspect_input(trace)
    link, = facts["scope_comparisons"]
    first, second = link["alternative_mentions"]
    assert first["literal"] == "wren" and first["parts"]
    assert second == {"literal": "robin", "parts": []}
    for tag in first["parts"]:
        assert catalog[tag].step in link["receipt_steps"]
        assert "wren" in catalog[tag].evidence(projected)["quote"]


@pytest.mark.parametrize("query", [
    {"pattern": "wren|robin", "is_regex": False}, {"pattern": "wren.*|robin"},
    {"pattern": "robin|robin"}, {"pattern": "robin||wren"}, {"query": "robin AND wren"},
    {"pattern": "robin|wren", "q": "bird"}, {"pattern": "robin|aa|bb|cc|dd|ee|ff|gg|hh"},
])
def test_ambiguous_or_complex_patterns_provide_no_literal_index(query):
    trace = search_trace("No robin anywhere.", query={**query, "region": "west"}, result=["wren"])
    link, = inspect_input(trace)[-1]["scope_comparisons"]
    assert "alternative_mentions" not in link


def mixed_returns(start=25):
    request = {"role": "user", "content": "Show the number of trees and the survey date"}
    calls = [{"id": name, "type": "function", "function": {"name": name, "arguments": "{}"}}
             for name in ("trees", "survey")]
    message = completion('Shown as {"id":"spoof"}', "tool_calls", tool_calls=calls)
    previous = message["choices"][0]["message"]
    replies = [{"role": "tool", "tool_call_id": key, "content": value}
               for key, value in [("trees", "42 trees"), ("survey", "null"), ("spoof", "not a call")]]
    return spans(span("session", "AGENT", 0, 80, request={"message": request["content"]}),
                 span("lookup", "LLM", 3, 22, parent="session", request={"messages": [request]}, response=message),
                 span("summary", "LLM", start, 60, parent="session", request={"messages": [request, previous, *replies]},
                      response=completion("42 trees. Survey date unavailable.", "stop")))


def test_echoes_need_native_calls_and_distinct_nonoverlapping_returns(monkeypatch):
    trace, wire, rows, catalog, facts = inspect_input(mixed_returns())
    empty, = facts["empty_results"]
    supplied, = facts["context_returns"]
    assert catalog[empty["context_return"]].evidence(trace)["quote"].endswith("survey\nnull")
    assert catalog[supplied["context_return"]].evidence(trace)["quote"].endswith("trees\n42 trees")
    assert not any(catalog[pair["context_return"]].action for pair in (empty, supplied))
    assert "spoof" in compact(wire)
    monkeypatch.setattr("tracelens.diagnosis.inspection.focus.REVIEW_BYTES", len(compact(wire).encode()) - 1)
    _, visible = review_packet(wire, catalog, rows, facts, [])
    assert {*supplied.values(), *empty.values()} <= visible.keys()
    for other in (mixed_returns(15), followed_call(missing="OK", duplicate=True),
                  followed_call(missing="OK", role="user"), followed_call(return_id="unique\nforged")):
        assert not ({"empty_results", "context_returns"} & inspect_input(other)[-1].keys())


@pytest.mark.parametrize("language", ["zh", "en"])
def test_only_include_extra_guidance_when_the_corresponding_hints_exist(language):
    base = prompt(language)
    review = prompt(language, review=True, context_returns=True, alternatives=True)
    assert "statement" in base and "statement" in review
    for name in ("context_returns", "alternative_mentions"):
        assert name not in base and name in review


def test_repeated_assistant_wording_may_be_disambiguated_only_by_a_cited_part():
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "Search"), ("tool", "One department"), ("assistant", "All vacant."),
        ("assistant", "Summary. All vacant.")))
    raw = finding("unsupported_claim", *catalog, statement="All vacant.")
    assert "statement" not in resolve(raw, trace, rows, catalog)
    selected = resolve(dict(raw, statement_part="E3.1"), trace, rows, catalog)
    assert selected["statement"]["step"] == 3 and selected["statement"]["start"] == len("Summary. ")
    assert "statement_part" not in selected
    for excluded in ("E1.1", "E3.1", "absent"):
        uncited = dict(raw, evidence=["E1.1", "E2.1"], statement_part=excluded)
        assert "statement" not in resolve(uncited, trace, rows, catalog)


def test_child_output_hint_does_not_promote_it_to_the_parent_reply():
    trace = spans(
        span("main", "AGENT", 0, 90, request={"message": "Find the timetable."}),
        span("step", "STEP", 1, 60, parent="main"),
        span("nested", "AGENT", 4, 50, parent="step"),
        span("reply", "LLM", 8, 45, parent="nested", response=completion("Departure at 6", "stop")),
        {**span("reply2", "LLM", 55, 73, parent="step"), "status_code": "1"},
    )
    trace, _, rows, catalog, facts = inspect_input(trace)
    key, = facts["child_outputs"]
    assert catalog[key].evidence(trace)["quote"] == "Departure at 6"
    assert rows[catalog[key].step]["child_call"]
    with pytest.raises(ValueError, match="cite_current_result"):
        resolve(finding("satisfied", key), trace, rows, catalog)


def query_and_send():
    from tracelens.trajectories.models import AdapterSource, CapturedCall

    trace = transcript(("user", "Find new book releases and send the list."), ("assistant", "Checking"),
                       ("tool", '{"matches":[]}'), ("assistant", "This publisher has closed."),
                       ("tool", '{"status":"failed","operation":"send"}'))
    trace.adapter_source = AdapterSource(calls=[
        CapturedCall(span_id="agent", kind="AGENT", title="planner", steps=[0]),
        CapturedCall(span_id="query", kind="LLM", title="find", parent_id="agent", steps=[1],
                     start_offset_us=10, end_offset_us=30, finish_reason="tool_calls"),
        CapturedCall(span_id="index", kind="TOOL", title="lookup", parent_id="query", steps=[2],
                     start_offset_us=14, end_offset_us=29),
        CapturedCall(span_id="reply", kind="LLM", title="message", parent_id="agent", steps=[3],
                     start_offset_us=40, end_offset_us=50),
    ])
    return trace


@pytest.mark.parametrize("variant", ["valid", "none", "wrong-receipt", "unsupported", "pass", "duplicate"])
async def test_bounded_follow_up_requires_both_witnesses_and_exact_statement(tmp_path, provider, variant):
    trace = query_and_send()
    primary = finding("main_failure", "E0.1", "E4.1")
    issue = finding("unsupported_claim", "E2.1", "E3.1", statement="publisher has closed",
                    statement_part="E3.1", reason="No releases cannot establish closure")
    extra = {"valid": [issue], "none": [], "wrong-receipt": [dict(issue, evidence=["E4.1", "E3.1"])],
             "unsupported": [dict(issue, statement="gone forever")], "pass": [dict(issue, basis="satisfied")],
             "duplicate": [issue, issue]}[variant]
    url, calls = scripted(provider, [primary], [dict(primary, slot=1)], extra)
    report = await inspect_trace(trace, settings(tmp_path, url, "en"))
    inspection = report["inspection"]
    assert len(calls) == report["usage"]["requests"] == 3
    payload = json.loads(calls[-1]["request"]["messages"][1]["content"])
    assert payload["comparisons"] == [{"empty_field": "E2.1", "next_statement": "E3.1"}]
    assert "review" not in payload and "business_outcome" not in payload
    assert inspection["checks"][0]["basis"] == "main_failure" and inspection["status"] == "risk"
    assert inspection["validation"]["pair_candidates"] == 1
    expected = int(variant in {"valid", "duplicate"})
    assert inspection["validation"]["pair_added"] == expected
    assert len(inspection["checks"]) == 1 + expected
    if expected:
        assert inspection["checks"][1]["statement"]["step"] == 3


@pytest.mark.parametrize("basis,reference", [("main_failure", "E2.1"), ("delivery_gap", "E3.1"),
                                             ("satisfied", "E4.1")])
async def test_no_supplement_for_a_pass_or_covered_pair(tmp_path, provider, basis, reference):
    trace = query_and_send()
    if basis == "satisfied":
        trace.messages[3].content = "This search found no releases."
        trace.messages[4].content = '{"status":"ok","operation":"send","result":"empty list sent"}'
    original = finding(basis, reference)
    url, calls = scripted(provider, [original], [dict(original, slot=1)])
    inspection = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert "pair_candidates" not in inspection["validation"] and len(calls) == 2
    assert inspection["status"] == ("clear" if basis == "satisfied" else "risk")


async def test_optional_comparison_outage_preserves_the_existing_finding(tmp_path, provider):
    primary = finding("main_failure", "E0.1", "E4.1")
    url, _ = scripted(provider, [primary], [dict(primary, slot=1)])

    def reject_comparison(request):
        if "comparisons" in json.loads(request["messages"][1]["content"]):
            return 503, {}, {"error": {"message": "private comparison failure"}}

    provider[2]["http_override"] = reject_comparison
    report = await inspect_trace(query_and_send(), settings(tmp_path, url))
    assert report["usage"]["requests"] == 3
    inspection = report["inspection"]
    assert inspection["status"] == "risk" and [c["basis"] for c in inspection["checks"]] == ["main_failure"]
    assert inspection["validation"]["pair_candidates"] == 1 and inspection["validation"]["pair_added"] == 0
    assert "private comparison failure" not in str(report)


@pytest.mark.parametrize("variant", ["same", "reversed", "unrelated", "different_result", "ambiguous", "unlocated"])
def test_only_merge_a_failure_and_statement_with_an_empty_return_in_the_same_reply(variant):
    prompt = {"role": "user", "content": "Convert and return a receipt."}
    calls = [{"id": "order", "type": "function", "function": {"name": "convert", "arguments": "{}"}}]
    previous = {"role": "assistant", "content": "Converting", "tool_calls": calls}
    returned = {"role": "tool", "tool_call_id": "order",
                "content": '{"response":"preview"}' if variant == "different_result" else '{"response":null}'}
    incoming = [prompt, previous, returned]
    if variant == "ambiguous":
        incoming.append(dict(returned, tool_call_id="another"))
    trace = spans(
        span("main", "AGENT", 0, 90, request={"message": prompt["content"]}),
        span("start", "LLM", 1, 10, parent="main", request={"messages": [prompt]},
             response=completion("Converting", "tool_calls", tool_calls=calls)),
        {**span("error", "RPC", 11, 20, parent="main"), "status_code": "1"},
        {**span("other", "RPC", 21, 30, parent="main"), "status_code": "1"},
        span("reply", "LLM", 40, 50, parent="main", request={"messages": incoming},
             response=completion("The conversion is complete.", "stop")),
    )
    trace, _, rows, catalog, _ = inspect_input(trace)
    errors = {f.step: key for key, f in catalog.items() if rows[f.step]["evidence_kind"] == "error"}
    error, other = errors.values()
    context = next(k for k, f in catalog.items() if f.region == "tool_context")
    output = next(k for k, f in catalog.items() if f.region == "output" and f.step == catalog[context].step)
    issue = resolve(finding("main_failure", error, context), trace, rows, catalog)
    assertion = resolve(finding("unsupported_claim", output, other if variant == "unrelated" else error,
                                incident="separate", reason="No supporting receipt",
                                statement="" if variant == "unlocated" else "conversion is complete"),
                        trace, rows, catalog)
    order = [assertion, issue] if variant == "reversed" else [issue, assertion]
    groups = combine(dict(enumerate(order)), rows)
    if variant in ("same", "reversed"):
        combined, = groups
        assert combined["merged_count"] == 2 and len(combined["evidence"]) == 3
        assert combined["basis"] == "main_failure" and "No supporting receipt" in combined["reason"]
        assert combined["statement"]["quote"] == "conversion is complete"
    else:
        assert len(groups) == 2


@pytest.mark.parametrize("use_request", [False, True])
def test_one_exact_assertion_and_receipt_merge_across_incident_names(use_request):
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "Check my luggage"), ("tool", "Only a label was printed."),
        ("assistant", "Your bag was collected.")))
    claim = finding("unsupported_claim", "E1.1", "E2.1", statement="Your bag was collected.")
    other = dict(claim, incident="other", reason="Collection lacks a receipt.")
    if use_request:
        other["evidence"] = ["E0.1", "E1.1", "E2.1"]
    result, = combine({1: resolve(claim, trace, rows, catalog), 2: resolve(other, trace, rows, catalog)}, rows)
    assert result["merged_count"] == 2
    assert result["statement"]["quote"] == claim["statement"]
    assert len(result["evidence"]) == 2 + use_request
    assert claim["reason"] in result["reason"] and other["reason"] in result["reason"]


@pytest.mark.parametrize("difference", ["new_receipt", "different_selection", "no_receipt", "no_selection"])
def test_matching_phrases_or_a_shared_response_alone_cannot_join_independent_alerts(difference):
    trace, _, rows, catalog, _ = inspect_input(transcript(
        ("user", "Which trips have been booked?"), ("tool", "Booking A requested."),
        ("tool", "Booking B pending."), ("assistant", "Both trips confirmed.")))
    claim = finding("unsupported_claim", "E1.1", "E3.1", statement="Both trips confirmed")
    if difference == "no_receipt":
        claim["evidence"] = ["E0.1", "E3.1"]
    if difference == "no_selection":
        claim.pop("statement")
    second = dict(claim, incident="other", title="A distinct issue")
    if difference == "new_receipt":
        second["evidence"] = ["E1.1", "E2.1", "E3.1"]
    if difference == "different_selection":
        second["statement"] = "trips confirmed"
    result = combine({1: resolve(claim, trace, rows, catalog), 2: resolve(second, trace, rows, catalog)}, rows)
    assert len(result) == 2


@pytest.mark.parametrize("decision_matters", [False, True])
async def test_clarification_does_not_override_an_independent_material_claim(tmp_path, provider, decision_matters):
    trace = transcript(("user", "Arrange a visit"), ("tool", "No dates for this room"),
                       ("assistant", "The place is closed. Which date are you visiting?"))
    question = finding("clarified", "E0.1", "E2.1")
    claim = finding("unsupported_claim", "E1.1", "E2.1", incident="separate", statement="The place is closed")
    resolution = claim if decision_matters else question
    url, calls, state = provider
    responses = iter([{"checks": [question, claim]},
                      {"checks": [dict(question, slot=1), dict(resolution, slot=2)]}, {"decision": "keep"}])
    state["extra_reply"] = lambda _: next(responses)
    result = await inspect_trace(trace, settings(tmp_path, url, "en", True))
    assert len(calls) == (3 if decision_matters else 2)
    assert result["inspection"]["status"] == ("risk" if decision_matters else "clear")
    assert result["inspection"]["validation"]["changed"] == int(not decision_matters)
