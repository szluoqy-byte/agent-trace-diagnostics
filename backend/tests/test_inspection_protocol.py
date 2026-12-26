"""Exercise the inspection protocol independently of any evaluation sample or live endpoint."""

import json

import pytest

from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.inspection.evidence import compact, prepare
from tracelens.diagnosis.inspection.fragments import packet
from tracelens.diagnosis.inspection.protocol import validate
from test_deepagent import completion, span
from test_inspection_engine import settings
from test_inspection_evidence import spans, transcript
from test_trajdebug import provider


def run():
    return transcript(("user", "Export each section."), ("tool", "Section 1 failed"),
                      ("tool", "Section 2 not found"), ("assistant", "Export stopped."))


def finding(*ids, **changes):
    return {"title": "First export stopped", "reason": "The first section failed.",
            "category": "execution_failure", "verdict": "risk", "dimension": "execution",
            "incident": "A", "evidence": list(ids), **changes}


def verified(*ids):
    return finding(*ids, title="Status relayed", reason="Accurate status update.",
                   category="verified", verdict="clear")


async def test_repair_only_invalid_slots_and_protect_successes(tmp_path, provider):
    url, calls, state = provider
    replies = iter([{"checks": [finding("E1.1"), finding("E7.1", incident="B", title="Missing section")]},
                    {"checks": [finding("E2.1", slot=1, title="overwrite"), finding("E3.1", slot=5),
                                finding("E2.1", incident="B", title="Missing section", slot=2)]}])
    state["extra_reply"] = lambda _: next(replies)
    report = await inspect_trace(run(), settings(tmp_path, url))
    body, repair = [json.loads(call["request"]["messages"][1]["content"]) for call in calls]
    assert "repair" not in body and body["execution"] == repair["execution"]
    assert not repair["repair"]["rewrite"]
    issue, = repair["repair"]["errors"]
    assert issue["slot"] == 2 and issue["error"] == "unknown_fragment"
    assert "First export stopped" not in str(repair)
    result = report["inspection"]
    assert result["status"] == "risk" and result["validation"] == {"repaired": 1, "unresolved": 0, "merged": 0}
    assert [i["title"] for i in result["checks"]] == ["First export stopped", "Missing section"]
    assert [i["evidence"][0]["quote"] for i in result["checks"]] == ["Section 1 failed", "Section 2 not found"]
    assert report["usage"]["requests"] == 2


@pytest.mark.parametrize("repair", ["duplicate", "network", "malformed", "wrong_id", "absent"])
async def test_partial_repair_failure_keeps_evidence_but_never_clears(tmp_path, provider, repair):
    url, calls, state = provider
    def replies(system, user):
        if "repair" not in json.loads(user):
            return {"checks": [verified("E3.1"), finding("E0.1", reason="INVALID_RESPONSE")]}
        if repair == "network":
            state["agentdebugx_error_status"] = 401
        return {"duplicate": {"checks": [finding("E2.1", slot=2)] * 2}, "malformed": "{",
                "wrong_id": {"checks": [finding("E5.1", slot=2)]}}.get(repair, {"checks": [finding("E1.1")]})
    state["extra_request_reply"] = replies
    report = await inspect_trace(run(), settings(tmp_path, url))
    result = report["inspection"]
    assert result["status"] == "insufficient" and result["validation"]["unresolved"] == 1
    assert report["usage"]["requests"] == 2 and "INVALID_RESPONSE" not in str(report) and "private gateway" not in str(report)
    kept, = result["checks"]
    assert kept["verdict"] == "clear"


async def test_repeated_event_merges_evidence_but_independent_alerts_remain(tmp_path, provider):
    url, calls, state = provider
    replies = iter([{"checks": [
        finding("E0.1", "E1.1", "E3.1", category="delivery_gap", dimension="delivery",
                reason="No first export.", title="Missing export"),
        finding("E1.1", "E1.1"),
        finding("E0.1", "E2.1", title="Second export", reason="Not found"),
        finding("E1.1", title="Separate impact", incident="B"),
        finding("E404.1"),
    ]}, "invalid"])
    state["extra_reply"] = lambda _: next(replies)
    result = (await inspect_trace(run(), settings(tmp_path, url)))["inspection"]
    assert result["status"] == "risk" and result["validation"] == {"merged": 1, "repaired": 0, "unresolved": 1}
    main, separate, other = result["checks"]
    assert main["merged_count"] == 2 and main["category"] == "execution_failure"
    assert main["reason"] == "No first export.\nThe first section failed."
    assert len(main["evidence"]) == 3 and separate["title"] == "Second export" and other["title"] == "Separate impact"


async def test_incomplete_history_does_not_force_review_and_broken_envelope_rewrites(tmp_path, provider):
    url, calls, state = provider
    trace = transcript(("assistant", "past " * 4000), ("user", "Add two and three"), ("assistant", "Five."))
    trace.messages[0].judgable = False
    replies = iter([{"checks": [finding("E2.1")], "outcome": "failed"}, {"checks": [verified("E2.1")]}])
    state["extra_reply"] = lambda _: next(replies)
    result = (await inspect_trace(trace, settings(tmp_path, url, language="en")))["inspection"]
    assert result["status"] == "clear" and result["coverage"]["limited"]
    assert result["validation"]["repaired"] == 1 and not result["coverage"]["critical_limited"]
    assert json.loads(calls[1]["request"]["messages"][1]["content"])["repair"]["rewrite"]


def test_history_within_an_action_is_not_a_current_witness():
    trace = spans(span("single", "LLM", 0, 50, request={"messages": [
        {"role": "assistant", "content": "old response"}, {"role": "user", "content": "new request"},
    ]}, response=completion("this response", "stop")))
    projected, _, execution = prepare(trace)
    _, catalog = packet(projected, execution)
    rows = {row["step"]: row for row in execution["messages"]}
    history = next(key for key, f in catalog.items() if f.region == "input")
    current = next(key for key, f in catalog.items() if f.region == "output")
    for bad in [finding(history), finding({"step": 0, "quote": "old response"}),
                finding(current, category="verified"), finding(current, slot=True)]:
        with pytest.raises(ValueError):
            validate(compact({"checks": [bad]}), projected, rows)
    good, = validate(compact({"checks": [verified(current)]}), projected, rows)
    assert "this response" in good["evidence"][0]["quote"]
