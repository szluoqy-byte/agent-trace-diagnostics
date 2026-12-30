"""Offline chain retrieval, evidence boundaries and exact-step projection."""

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from tracelens.evaluation import causal_chain as chain, causal_selection, chain_recall as recall
from tracelens.evaluation import event_selection as selection
from tracelens.trajectories.models import Message, Trajectory


CONFIG = SimpleNamespace(max_tokens=1800)
ACTIVE = recall.VERSIONS[107]


def trace(*events):
    entries = [x if isinstance(x, tuple) else ("assistant", x) for x in events]
    return Trajectory(task_description="look up the invoice", task_id="HIDDEN_ID", title="trace",
                      outcome="failed", annotation={"answer": "HIDDEN_LABEL"},
                      messages=[Message(step=i, role=role, content=text)
                                for i, (role, text) in enumerate(entries)])


def shared():
    return causal_selection.Shared(selection.Landmarks((), (), (), (), ()), (), ())


def link(**kwargs):
    return dict(dict(action="A0", evidence="C1", kind="decision", confidence="high",
                     state="survives", fault="读错客户编号", impact="导致选择错误发票"), **kwargs)


def output(*links):
    return dict(status="done", output=dict(links=list(links)))


def test_unlabelled_timeline_has_fixed_text_and_position_budgets():
    t = trace(*["[observed tool] " + "records " * 200 + "\n[response] inspect line " + str(i)
                for i in range(1100)])
    packet = chain.packet(t, CONFIG)
    assert packet.body["max_tokens"] == 1800 and "HIDDEN" not in str(packet.body)
    data = json.loads(packet.body["messages"][1]["content"])
    assert len(data["events"]) <= 144
    assert data["events"][0][0] == 0 and data["events"][-1][0] == 1099
    assert sum(len(text) for _, text in packet.excerpts.values()) <= chain.MAX_TEXT
    assert all(text in t.messages[s].content for s, text in packet.excerpts.values())
    assert all("records" not in text for k, (_, text) in packet.excerpts.items() if k.startswith("A"))


@pytest.mark.parametrize("bad", [dict(action="C0"), dict(action=0), dict(evidence="C0"),
                                 dict(evidence="unknown"), dict(state="repaired"),
                                 dict(kind="untrusted"), dict(fault=""), dict(confidence=None)])
def test_role_safe_deduplicated_citations(bad):
    t = trace("[observed tool] old result\n[response] inspect amount", ("tool", "invoice is wrong"),
              "acknowledge error")
    assert chain.packet(t, CONFIG) is None
    p = chain.packet(t, CONFIG, requested=True)
    assert chain.read(t, p, output(link(**bad))) == ()
    assert chain.read(t, p, {"status": "format"}) == ()
    first, = chain.read(t, p, output(link(), link()))
    assert first.step == 0 and first.strong and first.quote == "inspect amount"
    assert first.basis == 1 and first.support == "invoice is wrong"
    weak, = chain.read(t, p, output(link(evidence=None)))
    assert not weak.strong


def test_distinct_activity_and_user_turn_break_a_repeat():
    t = trace("Scrolled down", "Scrolled up", "Scrolled up", ("user", "Next section"),
              "Scrolled up", "Visited another page")
    assert not recall.index(t).runs
    g = recall.index(trace("Scrolled down", "Scrolled down", "Scrolled down", "Visited another page"))
    assert g.runs == (recall.Run(0, 2, 3, 3),)
    assert recall._run_owner(g, 3, (), require_link=True) is None
    assert recall._run_owner(g, 3, (), require_link=False) == 2


def test_program_repair_requires_explicit_issue_and_intervening_execution():
    program = "\x60\x60\x60python\nprint(x)\n\x60\x60\x60"
    g = recall.index(trace(program, "Please execute the script", "Please fix the error", program))
    assert recall._repair_owner(g, 3) == 0
    assert recall._repair_owner(g, 2) is None
    other = recall.index(trace(program, "Please execute the script", "Please review the next item", program))
    assert recall._repair_owner(other, 3) is None
    repaired = recall.index(trace(program, "exitcode: 1\nCode output: error", program,
                                  "exitcode: 0\nCode output: 42", "final"))
    assert recall._retry_owner(repaired, (), 4, "repair") is None


def test_direct_review_and_consumer_protection():
    t = trace("Please search invoices", "Searched expenses", "Please visit the third page",
              "Visited public records", "summarize")
    g = recall.index(t)
    assert g.assignments == ((0, 1), (2, 3))
    assert recall.review_needed(t, ACTIVE, g, shared())
    protected = replace(shared(), anchors=replace(shared().anchors, replies=((4, 1),)))
    assert not recall.review_needed(t, ACTIVE, g, protected)
    assert not recall.review_needed(t, recall.VERSIONS[72], g, shared())
    assert not recall.review_needed(t, ACTIVE, recall.index(trace("Visited alone")), shared())


def test_projection_reuses_one_timeline_and_only_same_action_text():
    t = trace("Please search invoices", "Searched expenses", "Please visit the third page",
              "Visited public records", "summarize")
    previous = {e: dict(step=4, cause="old summary", quotes=["summarize"], candidates=[4])
                for e in (*recall.MODE_ENGINES["deep"], "standard", "deep")}
    previous["chief"] = dict(step=None, candidates=[])
    records = {e: causal_selection.Record(e, {}, previous[e], {}, {}) for e in recall.MODE_ENGINES["deep"]}
    calls = []

    async def complete(stage, body):
        calls.append(stage)
        return output(link(action="A3", evidence="A1"))

    def run():
        return asyncio.run(recall.evaluate(t, CONFIG, previous, records, previous,
                                            shared(), complete, version=107))

    rows = run()
    assert calls == ["timeline"]
    for k in ("trajdebug", "agentdebugx", "standard", "deep"):
        r = rows[k]
        assert r["step"] == 3 and r["quotes"] == ("Visited public records",)
        assert r["basis"] == 1 and "old summary" not in r["cause"]
    assert rows["chief"]["step"] is None and not rows["chief"]["cause"]
    previous["trajdebug"] = {"step": 0, "candidates": [0], "cause": "different engine"}
    assert run()["standard"] == rows["standard"]


def test_never_reassign_output_as_program_or_inspection_as_write():
    def view(path):
        return json.dumps([{"function": {"name": "str_replace_editor",
                                         "arguments": json.dumps({"path": path, "command": "view"})}}])

    t = trace("import math", "exitcode: 0\nCode output: []", view("one"), view("two"))
    g = recall.index(t)
    assert g.empty == (0,) and 1 not in g.actions
    assert g.actions[2].kind == "tool"
    assert recall._view_target(g.actions[2]) != recall._view_target(g.actions[3])
    assert not chain.packet(trace(("user", "hi")), CONFIG, requested=True)


def test_reply_needs_an_unambiguous_result_and_protects_execution():
    from tracelens.evaluation import response_owner as ro

    t = trace("Searched invoices", "Quoted cost", ("user", "approved"), "Tool call: submit_order({})")
    g = recall.index(t)
    assert g.proposals == (1,)
    evidence = replace(shared(), anchors=replace(shared().anchors, replies=((1, 3),)))
    before = dict(step=3, candidates=[3, 1], route="previous")
    assert ro.adjust(t, before, g, evidence, ro.VERSIONS[124]).step == 3
    assert ro.adjust(t, before, g, evidence, ro.VERSIONS[109]).step == 1
    tie = replace(evidence, anchors=replace(evidence.anchors, replies=((1, 3), (0, 3))))
    assert ro.adjust(t, before, g, tie, ro.VERSIONS[124]).step == 3


def test_replacement_needs_program_receipt_and_never_uses_another_action_quote():
    from tracelens.evaluation import response_owner as ro

    program = "\x60\x60\x60python\nprint(records['wrong'])\n\x60\x60\x60"
    t = trace(program, ("tool", "exitcode: 1\nKeyError: wrong field"), "summarize")
    no_receipt = trace(program, ("tool", "pending"), "summarize")
    before = dict(step=2, candidates=[2], route="previous", cause="old summary", quotes=["summarize"])
    assert ro.adjust(no_receipt, before, recall.index(no_receipt), shared(), ro.VERSIONS[116]).step == 2
    packet = ro.request(t, CONFIG, 0)
    assert "HIDDEN" not in str(packet.body)
    assert json.loads(packet.body["messages"][1]["content"])["selected_actions"] == ["A0"]
    records = {e: causal_selection.Record(e, {}, {}, {}, {}) for e in recall.MODE_ENGINES["deep"]}
    previous = {e: before for e in (*records, "standard", "deep")}
    requests = []

    async def supplement(stage, body):
        requests.append(stage)
        return output(link(action="A2"))

    rows = asyncio.run(ro.evaluate(t, CONFIG, previous, previous, records, previous,
                                   shared(), supplement, version=116))
    assert requests == ["ground"]
    assert all(r["step"] == 0 and not r["cause"] and not r["quotes"] for r in rows.values())
