"""Replay boundaries, action identity, evidence and single-engine isolation."""

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from tracelens.evaluation import causal_replay as replay, causal_selection as policy
from tracelens.evaluation import event_explanation as text, event_selection as selection, interventions
from tracelens.trajectories.models import Message, Trajectory


SETTINGS = SimpleNamespace(max_tokens=1200)
VERSION = policy.VERSIONS[50]


def trace(*entries):
    messages = []
    for i, item in enumerate(entries):
        role, content = item if isinstance(item, tuple) else ("assistant", item)
        messages.append(Message(step=i, role=role, content=content))
    return Trajectory(task_description="repair invalid invoice rounding", task_id="HIDDEN_ID",
                      title="trace", outcome="failed", messages=messages, annotation={"answer": "HIDDEN_KEY"})


def evidence(t):
    return policy.Shared(selection.landmarks(t), interventions.edits(t), ())


def record(engine, start=0, incumbent=0):
    return policy.Record(engine, {"step": start}, {"step": incumbent}, {"source": "raw"}, {"source": "local"})


def test_packet_action_zero_bound_to_verbatim_spans():
    t = trace("[observed tool] copied answer\n[response] submit invalid amount",
              ("tool", "service refused amount"), "tell customer order failed")
    p = replay.packet(t, SETTINGS)
    assert "HIDDEN" not in str(p.body) and p.body["max_tokens"] == SETTINGS.max_tokens
    action = next(k for k, pair in p.spans.items() if pair == (0, "submit invalid amount"))
    context = next(k for k, (s, _) in p.spans.items() if s == 0 and k.startswith("C"))
    basis = next(k for k, (s, _) in p.spans.items() if s == 1)
    good = dict(action=action, support=basis, fault="bad amount", effect="rejection", correction="fix",
                confidence="high")

    def result(**override):
        return {"status": "done", "output": {"primary": {**good, **override}, "secondary": good}}

    finding, secondary = replay.read(t, p, result())
    assert finding.paired and finding.step == 0 and secondary is None
    for invalid in [dict(action=context), dict(action=23), dict(support="unknown"), dict(support=context),
                    dict(confidence="unverified"), dict(effect=good["fault"])]:
        assert replay.read(t, p, result(**invalid))[0] is None
    assert replay.nomination(t, p, result(action=context)) is None
    assert replay.read(t, p, {"status": "format"}) == (None, None)
    assert not replay.read(t, p, result(support=None))[0].paired


def test_temporal_sample_is_bounded_and_excludes_annotations():
    t = trace(*[f"repair {i} " + "x" * 1200 for i in range(1101)])
    p = replay.packet(t, SETTINGS)
    events = json.loads(p.body["messages"][1]["content"])["events"]
    assert len(events) <= 160 and events[0][0] == 0 and events[-1][0] == 1100
    assert sum(len(s) for _, s in p.spans.values()) <= 33000
    assert replay.packet(t.model_copy(update={"outcome": "succeeded"}), SETTINGS) is None
    assert replay.packet(trace(("user", "one"), "result"), SETTINGS) is None


def edit():
    return '[tool_calls]\n- editor({"path":"src/invoice.py","command":"str_replace","new_str":"rounding"})'


@pytest.mark.parametrize("response", ["not successfully edited", "exit code 1", "unknown", "修改失败"])
def test_receipt_required_for_compression_recovery(response):
    t = trace(edit(), ("tool", response))
    assert not policy.confirmed(t, evidence(t)).changes
    t = trace(edit(), "[observed assistant] I edited successfully\n[observed tool] denied\n[response] stop")
    assert not policy.confirmed(t, evidence(t)).changes


def test_stage_a_does_not_use_another_engine_and_checks_alignment():
    t = trace(edit(), ("tool", "file edited"), "closed")
    summaries = {str(i): {"th1": v, "th2": "review", "th3": "change invoice"}
                 for i, v in enumerate(["invoice rounding", "file edited", "closed"])}
    shared = evidence(t)
    assert not replay.from_compressions(t, SETTINGS, {"0": summaries["0"]})
    assert replay.from_compressions(t, SETTINGS, summaries)
    assert replay.revisions(t, SETTINGS, shared.changes) is None
    shared = replace(shared, replay=policy.Review(lead=2))
    for engine in ("chief", "trajdebug", "agentdebugx"):
        r = policy.Record(engine, {}, {}, {}, {})
        assert not policy.signals(t, r, shared)
        assert policy.decide(t, r, shared, {}, {}, VERSION, summaries={}).step is None
        pick = policy.decide(t, r, shared, {}, {}, VERSION, summaries=summaries)
        assert pick.step == (0 if engine == "trajdebug" else None)
        assert not policy.needs_recovery(t, r, shared, summaries, VERSION)
    mismatch = {**summaries, "0": {**summaries["0"], "th1": "unrelated"}}
    assert not policy.compressed_changes(t, mismatch, shared.changes)


def test_dual_cannot_take_a_third_member_or_its_reason():
    t = trace("first choice", "second choice", "third choice")
    keys = ("agentdebugx", "chief", "trajdebug")
    picks = {k: selection.Decision(i, "single", (i,)) for i, k in enumerate(keys)}
    reasons = {k: text.Reason(i, k) for i, k in enumerate(keys)}
    dual = policy.combine(picks, "standard", 2, evidence(t))
    assert dual.step in (0, 1) and 2 not in dual.candidates
    assert policy.project(t, "standard", dual.step, reasons, {"step": 2, "cause": "wrong"}).cause == keys[dual.step]
    assert policy.combine(picks, "deep", 2, evidence(t)).step == 2
    assert policy.combine(picks, "standard", 0, evidence(t)).step == 0
    with pytest.raises(ValueError):
        policy.combine(picks, "invalid", 2, evidence(t))


def test_old_step_cannot_supply_a_reason_or_a_vote_to_the_ablation():
    t = trace("wrong receipt", "approved")
    r = replace(record("trajdebug", 1, 0), previous={"step": 0, "cause": "past", "quotes": ["wrong receipt"]})
    shared = replace(evidence(t), replay=policy.Review(lead=0))
    cfg = policy.VERSIONS[31]
    x = policy.signals(t, r, shared, previous=False)
    assert all("previous" not in a for a in x.values())
    assert policy.decide(t, r, shared, x, {}, cfg).step == 1
    assert not policy.reason(t, 0, r, shared, cfg).cause
    assert not policy.reason(t, 1, r, shared, VERSION).cause
    assert not policy.needs_explanation(text.Reason(1, "available"), VERSION, r)


def test_consensus_skips_raw_replay_and_deduplicates_explanations():
    t = trace("incorrect amount", "failed")
    records = {k: record(k) for k in policy.MODE_ENGINES["deep"]}
    stages = []

    async def complete(stage, body):
        stages.append(stage)
        return {"status": "format"}

    def run():
        return asyncio.run(policy.evaluate(t, SETTINGS, records, {}, evidence(t), dict.fromkeys(records, {}),
                                           complete, version=50))

    assert all(r["step"] == 0 for r in run().values())
    assert stages == ["explain"]
    stages.clear()
    records.update({k: record(k, 0, 1) for k in ("agentdebugx", "chief")})
    rows = run()
    assert stages.count("causal") == 1
    assert rows["trajdebug"]["step"] == 0
    assert all(not r["cause"] for r in rows.values())
    records["chief"] = record("trajdebug")
    with pytest.raises(ValueError):
        run()


def test_only_identical_computation_can_bypass_empty_return():
    from tracelens.evaluation import action_owner as owner

    def script(expr, show):
        return "\x60\x60\x60python\nanswer = " + expr + "\n" + show + "\n\x60\x60\x60"

    empty = "exitcode: 0\nCode output:"
    for expr, display, previous, expected in (
        ("10", "print(answer)", empty, 0),
        ("20", "print(answer)", empty, 2),
        ("10", "print(answer + 1)", empty, 2),
        ("10", "print(answer)", empty + "value", 2),
        ("10", "print(answer)", "exitcode: 1\nCode output:", 2),
    ):
        t = trace(script("10", "answer"), previous, script(expr, display), empty + "10")
        links = owner.pairs(t)
        assert owner.producer(t, links, 3, True) == expected
        assert owner.producer(t, links, 3, False) == 2
    assert not owner.pairs(trace("thinking", "exitcode: 1"))
    assert not owner.pairs(trace(script("10", "answer"), "exitcode: 1\nNext action: retry"))
    assert not owner.pairs(trace(script("10", "answer"), ("user", "exitcode: 1")))


def test_owner_rebinds_reasons_without_cross_step_reuse():
    from tracelens.evaluation import action_owner as owner

    t = trace("import decimal", "exitcode: 1\nCode output: error")
    rows = {k: dict(step=1, cause="wrong owner", candidates=[1], route="old")
            for k in policy.MODE_ENGINES["deep"]}
    calls = []

    async def complete(stage, body):
        calls.append(stage)
        return {"status": "format"}

    result = asyncio.run(owner.evaluate(t, SETTINGS, rows, dict(standard={}, deep={}),
                                        evidence(t), complete, version=61))
    assert calls == ["explain"]
    for row in result.values():
        assert row["step"] == 0 and not row["cause"]
        assert len(row["candidates"]) <= 6


def test_owner_prefers_recent_verified_reply_only():
    from tracelens.evaluation import action_owner as owner, event_review

    t = trace(("user", "confirm"), ("tool", "available"), "wrong amount", ("tool", "new price"),
              "adjusted", '[tool_calls]' + '\n- submit()')
    f = event_review.Finding(2, "wrong amount", "bad", "missing", 1, "available", "decision", "high")
    shared = replace(evidence(t), checks=(f,))
    assert owner.proposal(t, shared, 5) is None
    recent = replace(f, step=4, quote="adjusted")
    assert owner.proposal(t, replace(shared, checks=(recent,)), 5) == 4
    assert owner.proposal(t, replace(shared, checks=(recent, f)), 5) is None


def test_training_transfer_variants_keep_boundaries():
    from tracelens.evaluation import transfer_selection as transfer

    original = {"step": 0, "candidates": [0, 1]}
    rows = {0: {"agreement": 1}, 1: {"score": 0.5}, 2: {"score": 1.2}}
    weights = {"score": 1.0}
    assert transfer.choose(64, original, rows, weights) == 1
    assert transfer.choose(65, original, rows, weights) == 2
    assert transfer.choose(66, original, rows, weights) == 0
    assert transfer.choose(67, original, rows, weights) == 2
    for v in range(68, 72):
        assert transfer.choose(v, original, rows, weights) == 0
        assert transfer.choose(v, original, {}, weights) == 0
    with pytest.raises(ValueError):
        transfer.choose(72, original, rows, weights)
