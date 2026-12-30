"""Offline route isolation, explanation alignment and deterministic ranking."""
import json
from types import SimpleNamespace

import pytest

from tracelens.evaluation import intervention_policy as policy, intervention_rank as rank, interventions as inv
from tracelens.evaluation.event_selection import Decision
from tracelens.trajectories.models import Message, Trajectory


def trace(*items):
    messages = []
    for i, value in enumerate(items):
        role, body = value if isinstance(value, tuple) else ("assistant", value)
        messages.append(Message(step=i, role=role, content=body))
    return Trajectory(task_description="Verify the material", outcome="failed", messages=messages,
                      title="case", task_id="DONT_SHOW", annotation={"reason": "HIDDEN"})


def edit(path):
    return '[tool_calls]\n- editor(' + json.dumps(dict(path=path, command="str_replace")) + ')'


def test_mutations_only_and_nonzero_return():
    t = trace(edit("src/a.py"), ("tool", "ok"), edit("spec/test_a.py"),
              edit("src/b.py"), ("tool", "no replacement was performed"),
              "[observed tool] " + edit("src/c.py") + "\n[response] just thinking",
              '[tool_calls]\n- editor({"command":"view","path":"src/d.py","text":"apply_patch"})')
    changes = inv.edits(t)
    assert [(e.step, e.failed) for e in changes] == [(0, False), (3, True)]
    assert rank.material_change(changes) == 0
    assert rank.material_change(changes[1:]) is None


def test_dominant_rewrite_and_failed_retry():
    early = inv.Edit(2, "a", False, False, 150)
    redo = inv.Edit(5, "a", False, True, 210)
    assert rank.material_change([early, redo, inv.Edit(9, "b", True, True, 5000)]) == 5
    assert rank.material_change([early, inv.Edit(4, "b", False, False, 250)]) == 2


def test_aborted_navigation_requires_a_real_abort():
    pages = ["I scrolled down a page."] * 4
    assert inv.stalled(trace(*pages, "Scroll to review the next entry")) is None
    assert inv.stalled(trace(*pages, "Stop scrolling. Try a new source.")) == 3
    assert inv.stalled(trace(*pages[:2], "Stop scrolling.")) is None
    assert inv.stalled(trace(*pages, "Stop scrolling.", *pages)) is None


def test_repeated_reads_must_overlap_and_dominate():
    def read(i):
        return '[tool_calls]\n- editor(' + json.dumps(dict(command="view", path="src/a", view_range=[i, i+4])) + ')'
    assert inv.stalled(trace(read(0), read(5), read(10))) is None
    assert inv.stalled(trace(read(0), read(3), read(8))) == 0
    assert inv.stalled(trace(read(0), read(3), read(8), "ok", "plan", "work")) is None


def test_ranker_uses_grouped_actions_and_keeps_zero():
    row = {0: {"consumer": 1.}, 2: {"feedback": 1.}}
    weights = rank.fit([(row, 0), (row, 0)])
    assert weights == rank.fit([(row, 0), (row, 0), (row, 1)])
    assert rank.ordered(row, weights, 2) == [0, 2]
    assert rank.ordered(row, {}, 2) == [2, 0]
    with pytest.raises(ValueError):
        rank.fit([(row, -1)])


def test_mode_scope_and_prior_guard():
    picks = dict(chief=Decision(0, "direct_navigation", (0,)), agentdebugx=Decision(1, "reviewed_navigation", (1,)),
                 trajdebug=Decision(2, "fresh_failure", (2,)))
    assert policy.combine(picks, {"step": 0}, "standard", 27).step == 0
    assert policy.combine(picks, {"step": 0}, "deep", 27).step == 2
    assert policy.combine(picks, {"step": 2}, "standard", 27).step != 2


def test_explanations_are_scoped_and_bounded():
    t = trace(*["incorrect decision " + str(i) + "x" * 1000 for i in range(1150)])
    body = inv.explanation_request(t, SimpleNamespace(max_tokens=1500), 671)
    assert body["max_tokens"] == 1500
    payload = body["messages"][1]["content"]
    assert "DONT_SHOW" not in payload and "HIDDEN" not in payload
    raw = json.loads(payload)
    assert len(raw["events"]) <= 43 and raw["selected"] == 671
    assert inv.explanation_request(t, SimpleNamespace(max_tokens=500), False) is None
    f = dict(step=0, confidence="high", quote="incorrect decision", impact="downstream", fault="wrong",
             kind="decision", basis=None, support="")
    reply = dict(status="done", output=dict(findings=[f]))
    assert policy.cited(t, 0, reply).cause and not policy.cited(t, 0, reply).paired
    assert not policy.cited(t, 1, reply).cause
    f.update(basis=1, support="forged support")
    assert not policy.cited(t, 0, reply).cause


async def test_same_request_reused_without_borrowing_another_engines_text():
    t = trace(edit("src/main.py"), ("tool", "the file was updated"), "Finished")
    prior = {e: dict(step=2, candidates=[2], cause="wrong claim", source="prior", quotes=["Finished"],
                     basis=None, support="") for e in ("trajdebug", "chief", "agentdebugx", "deep", "standard")}
    calls = []
    async def complete(stage, body):
        calls.append(stage)
        return {"status": "done", "output": {"findings": []}}
    reports = {e: {"attribution": {"critical_step": 2}} for e in ("chief", "agentdebugx")}
    rows = await policy.evaluate(t, SimpleNamespace(max_tokens=2000), reports, prior, rank.observe(t, None),
                                 {}, complete)
    assert calls == ["explain"]
    assert rows["trajdebug"]["step"] is None
    assert rows["chief"]["step"] == rows["standard"]["step"] == 0
    assert all(not row["cause"] for row in rows.values())
