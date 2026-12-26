"""An optional explanation must not bury an independent problem or invent a pass."""

import json

import pytest

from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.inspection.impact import apply_impact, disputed_clarification
from tracelens.diagnosis.inspection.protocol import resolve
from test_inspection_engine import settings
from test_inspection_evidence import transcript
from test_inspection_facts import inspect_input
from test_inspection_review import finding
from test_trajdebug import provider


CLAIM = "The sensor is asleep."
QUESTION = "Which station do you need?"
NOTE = {"decision": "incidental", "probe": "optional_read", "impact": "unchanged", "question": QUESTION,
        "request": "E0.1", "observation": "E1.1", "reply": "E2.1",
        "explanation": "We still need the station to show readings."}


def example():
    trace = transcript(("user", "Check the temperature."), ("tool", "Reading not available here."),
                       ("assistant", CLAIM + " " + QUESTION))
    trace.outcome = "unknown"
    claim = finding("unsupported_claim", "E1.1", "E2.1", statement=CLAIM, reason="The reason is uncertain.")
    clarified = finding("clarified", "E0.1", "E2.1", reason="The location is missing.")
    return trace, claim, clarified


@pytest.mark.parametrize("field,replacement", [
    ("decision", "keep"), ("probe", "required_operation"), ("impact", "changed"),
    ("request", "E2.1"), ("observation", "E0.1"), ("reply", "E1.1"), ("question", CLAIM),
    ("question", "Which time?"), ("question", "   "), ("explanation", " "), ("unexpected", "extra"),
])
def test_impact_must_match_verified_parts_and_exact_nonoverlapping_question(field, replacement):
    trace, claim, passed = example()
    trace, _, rows, catalog, facts = inspect_input(trace)
    items = {1: resolve(claim, trace, rows, catalog), 2: resolve(passed, trace, rows, catalog)}
    original = json.dumps(items)
    dispute = disputed_clarification(items, rows, catalog, facts)
    assert dispute and not apply_impact(json.dumps({**NOTE, field: replacement}), dispute, items, catalog, trace)
    assert json.dumps(items) == original


@pytest.mark.parametrize("case", ["incidental", "failure", "malformed", "business_failed", "other_risk",
                                  "unanchored_claim", "no_observation", "incomplete_review"])
async def test_only_confirmed_incidental_wording_can_become_a_note(tmp_path, provider, case):
    trace, claim, passed = example()
    if case == "business_failed":
        trace.outcome = "failed"
    if case == "unanchored_claim":
        claim.pop("statement")
    if case == "no_observation":
        claim["evidence"] = ["E0.1", "E2.1"]
    first = [claim, passed]
    if case == "other_risk":
        first.append(finding("delivery_gap", "E0.1", "E2.1", incident="two"))
    review = [dict(c, slot=n) for n, c in enumerate(first, 1)]
    if case == "incomplete_review":
        review = review[1:]
    url, calls, state = provider
    responses = iter([{"checks": first}, {"checks": review}, {} if case == "malformed" else NOTE])
    state["extra_reply"] = lambda _: next(responses)
    if case == "failure":
        state["http_override"] = lambda req: (
            (503, {}, {"error": {"message": "private failure"}})
            if "dispute" in json.loads(req["messages"][1]["content"]) else None)
    result = await inspect_trace(trace, settings(tmp_path, url, "en"))
    rec = result["inspection"]
    eligible = case in {"incidental", "failure", "malformed"}
    assert result["usage"]["requests"] == (3 if eligible else 2)
    # The test server records only requests that reach its response handler.
    assert len(calls) == result["usage"]["requests"] - int(case == "failure")
    assert rec["validation"].get("impact_checked", 0) == int(eligible)
    assert rec["validation"].get("clarification_notes", 0) == int(case == "incidental")
    if case == "incidental":
        assert rec["status"] == "clear" and rec["summary"] == passed["reason"]
        note, = rec["checks"]
        assert note["basis"] == "clarified" and note["statement"]["quote"] == CLAIM
        assert note["clarification_note"] == claim["reason"] + "\n" + NOTE["explanation"]
        assert sorted(e["step"] for e in note["evidence"]) == [0, 1, 2]
        final = json.loads(calls[2]["request"]["messages"][1]["content"])
        assert set(final) == {"execution", "dispute"}
        assert final["dispute"] == {"request": ["E0.1"], "reply": ["E2.1"],
                                    "observation": ["E1.1"], "statement": CLAIM}
    else:
        assert rec["status"] == "risk" and rec["checks"][0]["basis"] == "unsupported_claim"
        assert all("clarification_note" not in c for c in rec["checks"])
        assert "private failure" not in str(result)
