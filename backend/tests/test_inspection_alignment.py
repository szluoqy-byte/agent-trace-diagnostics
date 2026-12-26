"""Verbatim side-by-side excerpts are additional context, never sufficient to pass."""

import json

import pytest

from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.inspection.focus import action_choices, comparisons
from test_inspection_engine import settings
from test_inspection_evidence import transcript
from test_inspection_facts import inspect_input
from test_inspection_review import finding, scripted
from test_trajdebug import provider


@pytest.mark.parametrize("lang,reverse", [("en", True), ("en", False), ("zh", True), ("zh", False)])
async def test_review_can_distinguish_a_faithful_summary_from_reversed_polarity(tmp_path, provider, lang, reverse):
    source, reply = (("Community hall and garden are closed.", "Garden and hall are open." if reverse
                      else "Hall and garden closed.") if lang == "en" else
                     ("东馆与西馆今天均暂停开放。", "东馆和西馆均已开放。" if reverse else "东馆、西馆暂停开放。"))
    trace = transcript(("user", "Opening hours?"), ("tool", source), ("assistant", reply))
    original = finding("satisfied", "E1.1", "E2.1")
    final = finding("unsupported_claim", "E1.1", "E2.1", statement=reply) if reverse else original
    url, calls = scripted(provider, [original], [dict(final, slot=1)])
    report = await inspect_trace(trace, settings(tmp_path, url, lang))
    assert report["usage"]["requests"] == len(calls) == 2
    first, review = [json.loads(call["request"]["messages"][1]["content"]) for call in calls]
    assert "aligned" not in first and first["execution"] == review["execution"]
    pair, = review["aligned"]
    assert pair["reply"] == first["execution"]["messages"][2]["parts"][0]
    assert pair["receipt"] == first["execution"]["messages"][1]["parts"][0]
    rec = report["inspection"]
    assert rec["validation"]["aligned_pairs"] == 1
    assert rec["status"] == ("risk" if reverse else "clear")


@pytest.mark.parametrize("scope", ["not_cited", "unrelated", "child", "request", "two_proposals", "selection"])
def test_never_invent_a_comparison_from_another_check_or_omitted_part(scope):
    trace = transcript(("user", "Orange violet"), ("tool", "Orange violet."),
                       ("tool", "Orange coat."), ("assistant", "Orange violet. Yellow jacket."))
    _, wire, rows, catalog, _ = inspect_input(trace)
    proposal = finding("unsupported_claim", "E1.1", "E3.1")
    cases = [proposal]
    if scope == "child":
        rows[1]["child_call"] = True
    if scope == "not_cited":
        wire["messages"][1]["parts"][0]["answer_overlap"] = True
        proposal["evidence"] = ["E0.1", "E3.1"]
    if scope == "request":
        proposal["evidence"] = ["E0.1", "E3.1"]
    if scope == "unrelated":
        proposal["evidence"] = ["E2.1", "E3.1"]
    if scope == "two_proposals":
        cases = [finding("satisfied", "E1.1"), finding("satisfied", "E3.1")]
    if scope == "selection":
        proposal["statement"] = "Yellow jacket"
    assert comparisons(wire, catalog, rows, cases) == []


def test_capped_pairs_prioritize_recovered_passages_and_remain_verbatim():
    trace = transcript(("user", "List trees."), *(("tool", f"Cedar and birch {i}") for i in range(6)),
                       ("assistant", "Cedar, birch."))
    _, wire, rows, catalog, _ = inspect_input(trace)
    wire["messages"][5]["parts"][0]["answer_overlap"] = True
    proposals = [finding("satisfied", f"E{n}.1", "E7.1") for n in range(1, 7)]
    pairs = comparisons(wire, catalog, rows, proposals + proposals)
    assert len(pairs) == 3 and pairs[0]["receipt"]["id"] == "E5.1"
    assert len({p["receipt"]["id"] for p in pairs}) == 3


async def test_repair_suggests_only_action_ids_without_overriding_validation(tmp_path, provider):
    trace = transcript(("user", "Paint"), ("tool", "No pigments in stock."), ("assistant", "Cannot paint."))
    invalid = finding("main_failure", "E0.1")
    url, calls = scripted(provider, [invalid], [finding("main_failure", "E1.1")])
    report = await inspect_trace(trace, settings(tmp_path, url))
    first, second = [json.loads(call["request"]["messages"][1]["content"]) for call in calls]
    assert first["execution"] == second["execution"]
    assert second["repair"]["errors"][0]["error"] == "missing_current_action"
    assert set(second["repair"]["action_choices"]) == {"E1.1", "E2.1"}
    assert report["inspection"]["checks"][0]["evidence"][0]["quote"] == "No pigments in stock."


def test_repair_choice_limit_excludes_history_and_prioritizes_current_errors():
    trace = transcript(("user", "Find a bed"), *(("tool", f"Hotel {i}: none.") for i in range(30)))
    _, _, rows, catalog, _ = inspect_input(trace)
    rows[28]["evidence_kind"] = rows[30]["evidence_kind"] = "error"
    rows[28]["child_call"] = True
    choices = action_choices(catalog, rows)
    assert len(choices) == 24 and choices[0] == "E30.1"
    assert "E28.1" not in choices and "E0.1" not in choices
