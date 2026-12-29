"""Original source offsets, reuse boundaries and fixed-step model replies."""

from copy import deepcopy
import json

import pytest

from test_trajdebug import provider
from test_upstream import chain
from tracelens.config import Settings
from tracelens.diagnosis import corroboration as c


def quotes(reports):
    reports["agentdebugx"]["evidence"] = [
        dict(step=1, quote="issue_refund()", source_kind="original"),
        dict(step=3, quote="unapproved refund", source_kind="original"),
    ]


async def test_reuse_requires_an_explicit_consumer_and_two_bound_steps():
    trace, reports, rows = chain()
    quotes(reports)
    original = deepcopy(reports)
    out = await c.synthesize(trace, reports, None, mode="standard")
    assert reports == original and out["attachment"] == "dependency"
    assert out["calls"] == out["requests"] == 0 and out["critical_step"] == 1
    assert [x["step"] for x in out["evidence"]] == [1, 3]
    assert [x["role"] for x in out["evidence"]] == ["candidate", "context"]
    for pos in (1, 3):
        assert f"Wrong refund facts in step {pos}" in out["cause"]
    assert "Wrong refund facts in step 2" not in out["cause"]
    rows[2]["data_issue"]["source_step"] = 2
    assert (await c.synthesize(trace, reports, None, mode="standard", explain=False))["status"] == "step_only"


@pytest.mark.parametrize("edit", ["partial", "compressed", "wrong_step", "broken_edge"])
def test_no_rebinding_neighbor_quote_or_deducing_missing_effect(edit):
    trace, reports, rows = chain()
    quotes(reports)
    root = reports["agentdebugx"]["evidence"][0]
    if edit == "partial":
        root["quote"] = "issue_refund(a)"
    if edit == "compressed":
        root["source_kind"] = "compressed"
    if edit == "wrong_step":
        root["step"] = 2
    if edit == "broken_edge":
        rows[0]["impact"]["affected_steps"] = [2]
    out, req = c.prepare(trace, reports, None, mode="standard", explain=False)
    assert req is None and out["status"] == "step_only"


def test_native_summary_can_use_an_identifier_only_with_same_position_corroboration():
    trace, reports, rows = chain()
    reports["trajdebug"] = {"attribution": {"critical_step": 3, "summary": "The call to releaseEscrow was too early."}}
    trace.messages[3].content = "I used releaseEscrow before checking the invoice."
    rows[2]["data_issue"]["explanation"] = "releaseEscrow called without approval"
    out, _ = c.prepare(trace, reports, None, mode="deep", explain=False)
    assert out["attachment"] == "shared_terms" and out["source"] == "trajdebug"
    ref = out["evidence"][0]
    assert trace.messages[3].content[ref["start"]:ref["end"]] == ref["quote"]
    reports["trajdebug"]["attribution"]["critical_instance_id"] = "fixed"
    assert c.prepare(trace, reports, None, mode="deep", explain=False)[0]["status"] == "step_only"
    del reports["trajdebug"]["attribution"]["critical_instance_id"]
    rows[2]["data_issue"]["explanation"] = "other reason"
    assert c.prepare(trace, reports, None, mode="deep", explain=False)[0]["status"] == "step_only"
    rows[2]["data_issue"]["explanation"] = "releaseEscrow called without approval"
    trace.task_description += " Verify releaseEscrow"
    assert c.prepare(trace, reports, None, mode="deep", explain=False)[0]["status"] == "step_only"


def test_extended_excerpt_keeps_the_native_quote_and_checks_uniqueness_and_field():
    trace, _, _ = chain()
    msg = trace.messages[3]
    msg.content = "Search done. I used TicketOmega without approval."
    item = {"cause": 'Used "TicketOmega" without approval.',
            "evidence": [{"quote": "Search done.", "step": 3, "start": 0, "end": 12}]}
    r = c._extend(msg, item)
    assert r["attachment"] == "extended" and r["evidence"][0]["quote"] == msg.content
    msg.evidence_fields = [dict(field="observation", start=0, end=12, source_start=0)]
    assert c._extend(msg, item) == item
    msg.evidence_fields = []
    msg.content += " TicketOmega"
    assert c._extend(msg, item) == item


@pytest.mark.parametrize("text,words", [
    ("Agent role", ["Agent"]), ("ACCOUNTNUMBER1", ["ACCOUNTNUMBER"]), ("Paid 11000", ["1000"]),
    ("releaseEscrowNow", ["releaseEscrow"]), ("Refund done", ["Refund"]),
    ("alpha " + "x" * 500 + " beta", ["alpha", "beta"]),
])
def test_reject_weak_literal_or_nonlocal_match(text, words):
    trace, _, _ = chain()
    trace.messages[1].content = text
    assert c._focus(trace, 1, words) is None


@pytest.mark.parametrize("reply,status", [
    (dict(action="A0", basis="B1", cause="Wrong request. The refund was unauthorized."), "explained"),
    (dict(action="A1", basis="B0", cause="Reversed"), "unbound"),
    (dict(action="B1", basis="A0", cause="Wrong roles"), "unbound"),
    (dict(action="A0", basis="B0", cause="Repeated"), "unbound"),
    (dict(action="A0", basis="B999", cause="Outside"), "unbound"),
    (dict(action=False, basis=1, cause="No IDs"), "unbound"),
    (dict(action="A0", basis="B1", cause="Wrong step", step=3), "format"),
    ({}, "abstained"),
])
async def test_single_call_cannot_overrule_a_promoted_choice(tmp_path, provider, reply, status):
    trace, reports, _ = chain()
    reports["trajdebug"] = {"attribution": {"critical_step": 1, "summary": "SECRET_OTHER_MODE"}}
    endpoint, calls, state = provider
    state["extra_reply"] = lambda _: reply
    s = Settings(model="mock", base_url=endpoint, data_dir=tmp_path, prompt_language="en")
    out = await c.synthesize(trace, reports, s, mode="standard")
    assert out["status"] == status and out["critical_step"] == 1
    assert out["requests"] == out["calls"] == len(calls) == 1
    payload = calls[0]["request"]["messages"][1]["content"]
    assert "SECRET" not in payload and "critical_error_step" not in payload
    excerpts = json.loads(payload)["excerpts"]
    assert all(r["id"] == ("A" if r["step"] == 1 else "B") + str(j) for j, r in enumerate(excerpts))
    if status == "explained":
        assert out["evidence"][0]["quote"] == trace.messages[1].content
        assert out["evidence"][1]["quote"] == trace.task_description
    else:
        assert "evidence" not in out and "cause" not in out


async def test_weak_single_summary_no_call_and_no_reuse_outside_mode():
    trace, reports, _ = chain()
    reports["chief"]["official_output"] = {}
    reports["trajdebug"] = {"attribution": {"critical_step": 3, "summary": "private"}}
    out = await c.synthesize(trace, reports, None, mode="standard")
    assert out["critical_step"] == 3 and out["status"] == "step_only" and not out["calls"]
    trace.outcome = "unknown"
    assert (await c.synthesize(trace, reports, None, mode="deep"))["status"] == "unavailable"
