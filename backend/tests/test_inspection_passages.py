"""The inspector can recover a relevant middle excerpt without reading arbitrary archive fields."""

import pytest

from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.inspection.evidence import EXECUTION_BYTES, MESSAGE_BYTES, compact, execution_input, prepare
from tracelens.diagnosis.inspection.focus import review_packet
from tracelens.diagnosis.inspection.fragments import packet
from tracelens.diagnosis.inspection.passages import MAX_PASSAGES, WINDOW, archived_gap, best_passage, phrases
from tracelens.diagnosis.inspection.protocol import validate
from tracelens.trajectories.gdeclaw.projection import projected_tool_results
from tracelens.trajectories.ingest import parse_upload
from tracelens.trajectories.registry import prepare_failure_trace
from test_gdeclaw_archive import encode, event, packed
from test_inspection_engine import settings
from test_inspection_evidence import transcript
from test_inspection_review import finding, scripted
from test_trajdebug import provider


def receipt_archive():
    header = {"type": "session.header", "seq": 0, "root_session_id": "accounts", "root_agent_id": "assistant"}
    statement = "Coverage applies to parrot / canary / finch / penguin."
    receipt = "intro " * 3600 + "\nRegistered: PARROT, canary, finch, penguin.\n" + "appendix " * 3000
    records = [
        header, event("trace.started", 1, {"input": [{"role": "user", "content": "Which birds are covered?"}]}),
        event("tool.queued", 2, {"tool_call_id": "q", "tool_name": "read", "input": {"section": "zoo"}}),
        event("tool.completed", 3, {"tool_call_id": "q", "tool_name": "read", "state": "success",
                                    "response": {"password": "private-secret", "text": receipt},
                                    "headers": {"secret": "private-header"}, "custom": "private-unrelated"}),
        event("message.observed", 4, {"message": {"role": "assistant", "content": statement}}),
        event("trace.completed", 5, {"status": "completed"}),
    ]
    return parse_upload(packed([("audit/events_items.jsonl", b"\n".join(map(encode, records)))]),
                        "audit.zip", workbench=True)[0]


def test_archive_recovery_uses_same_normalized_field_and_binds_the_report_snapshot():
    trace = receipt_archive()
    original = trace.model_dump()
    prior, prior_snapshot = prepare_failure_trace(trace)
    assert "Registered:" not in prior.messages[3].content
    result, snapshot, execution = prepare(trace)
    assert trace.model_dump() == original
    assert snapshot["messages"][3]["content"] == result.messages[3].content
    assert prior_snapshot["version"] == snapshot["version"] and 3 in snapshot["deferred_steps"]
    wire, catalog = packet(result, execution)
    assert not any(x in compact([wire, snapshot]) for x in ("private-secret", "private-header", "private-unrelated"))
    hit, = [p for r in wire["messages"] for p in r["parts"] if p.get("answer_overlap")]
    assert "Registered: PARROT, canary, finch, penguin." in hit["text"] and len(hit["text"]) <= WINDOW
    evidence = catalog[hit["id"]].evidence(result)
    assert evidence["field_path"] == "/data/response"
    fields = {path: text for _, path, text in projected_tool_results(result, [3])}
    assert fields[evidence["field_path"]][evidence["field_start"]:evidence["field_end"]] == hit["text"]
    assert snapshot["messages"][3]["content"][evidence["start"]:evidence["end"]] == hit["text"]
    assert archived_gap(prior.messages[3], "/data/response", "wrong source") is None


def long_trace():
    content = "left " * 4600 + "Central Harbor Express stops here" + " right" * 4300
    return transcript(("user", "What train stops here?"), ("tool", content),
                      ("assistant", "The Central Harbor Express."))


async def test_local_receipt_and_review_use_the_same_verbatim_middle_part(tmp_path, provider):
    trace = long_trace()
    original = trace.messages[1].content
    projected, snapshot, execution = prepare(trace)
    wire, catalog = packet(projected, execution)
    assert snapshot is None and original == projected.messages[1].content
    hit, = [p for m in wire["messages"] for p in m["parts"] if p.get("answer_overlap")]
    assert "Central Harbor Express" in hit["text"]
    assert catalog[hit["id"]].action
    rows = {m["step"]: m for m in execution["messages"]}
    check = finding("satisfied", "E2.1", hit["id"])
    url, calls = scripted(provider, [check], [dict(check, slot=1)])
    result = (await inspect_trace(trace, settings(tmp_path, url)))["inspection"]
    assert len(calls) == 2 and all("answer_overlap" in c["request"]["messages"][0]["content"] for c in calls)
    proof = result["checks"][0]["evidence"][1]
    assert original[proof["start"]:proof["end"]] == hit["text"]
    legacy = {"verdict": "risk", "dimension": "execution", "category": "execution_failure",
              "reason": "test", "title": "audit", "evidence": [{"step": 1, "quote": "Central Harbor Express"}]}
    assert validate(compact([legacy]), trace, rows)[0]["evidence"][0]["start"] == original.index("Central Harbor")
    legacy["evidence"][0]["quote"] = "left Central Harbor Express stops here right" + " right" * 45
    assert legacy["evidence"][0]["quote"] in original
    with pytest.raises(ValueError):
        validate(compact([legacy]), trace, rows)


def test_supplementation_preserves_steps_size_caps_and_review_visibility():
    items = [("user", "Find items")]
    items.extend(("tool", "small " * 370 + f"Central Harbor Express {n} result" + " end" * 950)
                 for n in range(19))
    items.append(("assistant", "The Central Harbor Express was listed."))
    trace = transcript(*items)
    baseline = execution_input(trace, None)
    projected, _, execution = prepare(trace)
    wire, catalog = packet(projected, execution)
    rows = {r["step"]: r for r in execution["messages"]}
    assert {r["step"] for r in baseline["messages"]} <= rows.keys()
    assert len(compact(wire["messages"]).encode()) <= MESSAGE_BYTES
    assert len(compact(wire).encode()) <= EXECUTION_BYTES
    matches = {p["id"] for m in wire["messages"] for p in m["parts"] if p.get("answer_overlap")}
    assert 0 < len(matches) <= MAX_PASSAGES
    _, visible = review_packet(wire, catalog, rows, {}, [{"evidence": ["E20.1"]}])
    assert matches <= visible.keys()


def test_no_query_expansion_from_role_text_or_an_unrelated_answer():
    trace = long_trace()
    trace.messages[0].content = "Central Harbor Express"
    trace.messages[2].content = "The answer is not available."
    _, _, execution = prepare(trace)
    assert not any("passage_start" in r for r in execution["messages"])
    assert "Central Harbor" not in execution["messages"][1]["content"] + execution["messages"][1]["tail"]
    assert not list(phrases("same same same"))
    assert not list(phrases("--------- ======= -----"))
    assert best_passage("Red Blue Green", 0, 14, {("red", "blue", "canary")}) is None


@pytest.mark.parametrize(("terms", "delimiter", "offset"), [
    (("东部场馆", "北区书店", "南海花园", "风景步道"), "、", 9001),
    (("Birchwood", "Rivergate", "Pinecrest", "Frostwood"), "\n", 12003),
    (("銀色車両", "Gartenhaus", "Satışlar", "白色展台"), " · ", 16005),
    (("München", "Zürich", "Gdańsk", "Kraków"), "，", 22007),
])
def test_middle_passage_maps_unicode_offsets_and_requires_the_answer(terms, delimiter, offset):
    # The byte budget is in UTF-8. Source offsets are in characters, even next
    # to non-BMP characters, combining marks, and escaped control characters.
    needle = delimiter.join(terms)
    body = ("🌱e\u0301\t文\n" * offset)[:offset] + "\n" + needle + "\n" + "木" * 12000
    query = " / ".join(terms)
    for answer in (query, "Please clarify."):
        trace = transcript(("user", query), ("tool", body), ("assistant", answer))
        projected, _, execution = prepare(trace)
        wire, catalog = packet(projected, execution)
        assert len(compact(wire).encode()) <= EXECUTION_BYTES
        assert len(compact(wire["messages"]).encode()) <= MESSAGE_BYTES
        matches = [p for row in wire["messages"] for p in row["parts"] if p.get("answer_overlap")]
        if answer != query:
            assert not matches
            continue
        hit, = matches
        proof = catalog[hit["id"]].evidence(projected)
        assert proof["step"] == 1 and needle in hit["text"]
        assert body[proof["start"]:proof["end"]] == proof["quote"] == hit["text"]
