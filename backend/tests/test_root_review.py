"""Synthetic checks for evidence isolation, fixed budgets and paired attribution."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from tracelens.evaluation import action_contrast as contrast
from tracelens.evaluation import event_explanation as explanation
from tracelens.evaluation import event_review as review
from tracelens.evaluation import event_selection as selection
from tracelens.evaluation import root_review as runner
from tracelens.trajectories.models import Message, Trajectory


SETTINGS = SimpleNamespace(max_tokens=2048)


def trace(*values):
    messages = []
    for step, val in enumerate(values):
        role, content = ("assistant", val) if isinstance(val, str) else val
        messages.append(Message(step=step, role=role, content=content))
    return Trajectory(title="independent", task_id="HIDE_ID", task_description="Check sold stock",
                      annotation={"reason": "HIDE_LABEL"}, outcome="failed", messages=messages)


def answer(**values):
    item = dict(step=0, quote="ship 400", basis=1, support="stock: 40", fault="wrong quantity",
                impact="short delivery", confidence="high", kind="decision")
    return dict(status="done", output=dict(findings=[{**item, **values}]))


def simple():
    return trace("[observed user] ship 200\n[response] ship 400", ("tool", "stock: 40"), "ship 400")


def test_current_action_only_and_zero_preserved():
    t = simple()
    result, = review.findings(t, answer())
    assert result.step == 0 and result.basis == 1
    assert not review.findings(t, answer(), focus=(2,))
    assert not review.findings(t, answer(quote="ship 200"))
    assert not review.findings(t, answer(step=1, quote="stock: 40", basis=0, support="ship 400"))
    t.messages[0].judgable = False
    assert not review.findings(t, answer())


@pytest.mark.parametrize("overrides", [
    dict(step=False), dict(step=-1), dict(step=9), dict(basis=True), dict(basis=0), dict(basis=-1),
    dict(basis=2, support="ship 400"), dict(support="stock: 90"), dict(fault="  "),
    dict(confidence="low"), dict(quote="ship"), dict(impact="wrong quantity"), dict(kind="arbitrary"),
])
def test_invalid_results_do_not_promote_or_explain(overrides):
    assert not review.findings(simple(), answer(**overrides))


def test_long_projection_bounded_and_preserves_original_ids():
    t = trace(*["[observed tool] " + "X" * 1400 + "\n[response] verify delivery " + str(j)
                for j in range(1300)])
    body = review.request(t, SETTINGS, focus=(649,))
    payload = body["messages"][1]["content"]
    assert "HIDE_LABEL" not in payload and "HIDE_ID" not in payload
    events = json.loads(payload)["events"]
    ids = [e["id"] for e in events]
    assert len(events) <= review.MAX_EVENTS
    assert {0, 648, 649, 650, 1299} <= set(ids)
    assert events[ids.index(649)]["action"].endswith("649")
    assert len(payload) <= 88000 and body["max_tokens"] == SETTINGS.max_tokens
    assert review.request(simple(), SETTINGS) is None
    assert review.request(simple(), SETTINGS, focus=(1,)) is None


def test_indexed_collision_and_cross_step_references_rejected():
    t = simple()
    packet = contrast.Packet({}, (0,), ((0, True, "ship 400"), (1, False, "stock: 40"), (2, True, "ship 400")))
    result, = contrast.read(t, packet, answer(action=0, basis=1, excludes=[dict(ref=2, why="symptom")]))
    assert result.finding.step == 0 and result.exclusions == ((2, "symptom"),)
    for update in (dict(action=True), dict(action=2), dict(action=-1), dict(basis=0), dict(basis=22),
                   dict(action=1), dict(impact="第15步发生了错误")):
        assert not contrast.read(t, packet, answer(**{"action": 0, "basis": 1, **update}))


def test_single_claim_never_copied_to_identical_text_in_another_turn():
    t = simple()
    claim = dict(step=0, quotes=["ship 200", "ship 400"], cause="wrong count")
    assert not explanation.explain(t, 2, originals=(claim,)).cause
    r = explanation.explain(t, 0, originals=(claim,))
    assert r.quotes == ("ship 400",)


def test_consensus_on_symptom_does_not_become_a_new_vote():
    t = trace(("user", "item cost"), "[tool_calls] lookup", ("tool", "cost 42"),
              "[tool_calls] lookup next", ("tool", "cost 48"), "quote total 900",
              ("user", "please proceed"), "[tool_calls] charge 900")
    reports = {name: {"attribution": {"critical_step": s}}
               for name, s in zip(runner.ENGINES, [5, 7, 7])}
    picks = {k: selection.Decision(r["attribution"]["critical_step"], "incumbent", ())
             for k, r in reports.items()}
    marks = selection.landmarks(t)
    assert marks.consumer == 5
    assert selection.combine(t, reports, picks, marks, (), mode="deep").step == 5
    assert selection.combine(t, reports, picks, marks, (), mode="standard").step == 7


def test_later_actual_edit_can_override_earlier_inspection():
    t = trace("I will look into the setting", "Inspect the file",
              '[tool_calls] edit({"command":"str_replace","path":"src/rate.py"})')
    reports = {"agentdebugx": {"attribution": {"critical_step": 2}},
               "chief": {"attribution": {"critical_step": 0}}}
    picks = {k: selection.Decision(r["attribution"]["critical_step"], "incumbent", ())
             for k, r in reports.items()}
    assert selection.combine(t, reports, picks, selection.landmarks(t), (), mode="standard").step == 2


async def test_no_leak_to_dual_and_no_fabrication_for_missing_engine():
    t = simple()
    nodes = {"agentdebugx": {"attribution": {"critical_step": 0}},
             "chief": {"attribution": {"critical_step": 0}}}
    claims = {k: dict(step=0, quotes=["ship 400"], cause="same explanation") for k in nodes}
    pending = []
    async def complete(stage, body):
        pending.append(stage)
        return {"status": "connection"}
    saved = deepcopy((nodes, claims))
    first = await runner.evaluate(t, SETTINGS, nodes, {}, claims, complete)
    assert (nodes, claims) == saved
    assert first["trajdebug"].decision.step is None
    assert first["standard"].decision.step == 0 and not pending
    nodes["trajdebug"] = {"official_output": {"critical_error": {"unified_critical_step": 2}},
                          "attribution": {"critical_step": 2}}
    claims["trajdebug"] = dict(step=2, cause="another explanation", quotes=["ship 400"])
    second = await runner.evaluate(t, SETTINGS, nodes, {}, claims, complete)
    assert second["standard"] == first["standard"]
    claims["agentdebugx"]["step"] = 2
    with pytest.raises(ValueError):
        await runner.evaluate(t, SETTINGS, nodes, {}, claims, complete)


async def test_one_raw_check_per_distinct_step_and_graceful_failure():
    t = simple()
    nodes = {"agentdebugx": {"attribution": {"critical_step": 0}},
             "trajdebug": {"official_output": {"critical_error": {"unified_critical_step": 0}},
                           "attribution": {"critical_step": 0}}}
    calls = []
    async def complete(stage, body):
        calls.append(stage)
        return {"status": "http"}
    result = await runner.evaluate(t, SETTINGS, nodes, {}, {}, complete)
    assert calls == ["verify"]
    assert result["deep"].decision.step == 0 and not result["deep"].reason.cause
    t.outcome = "success"
    assert not await runner.evaluate(t, SETTINGS, nodes, {}, {}, complete)
    assert calls == ["verify"]


def test_one_sided_lead_is_not_a_verdict():
    t = simple()
    report = {"attribution": {"critical_step": 2}}
    weak = answer(support="stock: 99")
    assert review.leads(t, weak) == (0,)
    assert not review.findings(t, weak)
    pick = selection.choose(t, "agentdebugx", report, 2, {}, selection.landmarks(t), (),
                            leads_only=review.leads(t, weak))
    assert pick.step == 2 and pick.candidates == (2, 0)


def test_relay_requires_corroboration_and_verbatim_instruction():
    instruction = "Please forward the approved shipment of four hundred containers to the port."
    t = trace(("user", "only forty"), f"Decision: {instruction}", instruction)
    report = {"attribution": {"critical_step": 2}}
    finding = review.findings(t, answer(step=1, quote="four hundred", basis=0, support="only forty"))[0]
    args = (t, "chief", report, 2, {}, selection.landmarks(t), (finding,))
    assert selection.choose(*args).step == 2
    assert selection.choose(*args, contrasts=(contrast.Contrast(finding, ()),)).step == 1
    t.messages[2].content += " Check the available count first."
    assert selection.choose(*args, contrasts=(contrast.Contrast(finding, ()),)).step == 2


def test_many_edits_keep_distinct_steps_with_bounded_packets():
    t = trace(*[f'[tool_calls] edit({{"command":"str_replace","path":"src/a.py","new_str":"v={i}"}})'
                for i in range(350)])
    marks = selection.landmarks(t)
    assert len(marks.edits) == 350
    packet = contrast.packet(t, SETTINGS, marks, ())
    assert 0 in packet.targets and 349 in packet.targets
    assert len(packet.targets) <= contrast.MAX_FOCUS and len(packet.refs) <= contrast.MAX_SPANS
    assert "HIDE_LABEL" not in str(packet.body)
    pool = selection.pool(t, "chief", {"attribution": {"critical_step": 200}}, 200, {}, (), marks)
    assert len(pool) == len(set(pool)) <= selection.MAX_CANDIDATES
    assert {0, 200, 349} <= set(pool)


def test_observed_and_test_edits_are_not_production_changes():
    t = trace('[observed tool] {"command":"str_replace","path":"src/b.py"}\n[response] review result',
              '[tool_calls] edit({"command":"str_replace","path":"tests/test_rate.py"})',
              '[tool_calls] edit({"command":"str_replace","path":"src/rate.py"})')
    assert selection.landmarks(t).edits == (2,)


async def test_real_projection_contract_with_fake_completion_and_distinct_engines():
    t = trace("ship 400", ("tool", "stock: 40"), *["check remaining availability"] * 50)
    nodes = {"agentdebugx": {"attribution": {"critical_step": 0}},
             "chief": {"attribution": {"critical_step": 0}}}
    calls = []

    async def complete(stage, body):
        assert "HIDE_LABEL" not in str(body) and "HIDE_ID" not in str(body)
        calls.append(stage)
        return answer()

    result = await runner.evaluate(t, SETTINGS, nodes, {}, {}, complete)
    assert calls == ["scan"]
    assert result["standard"].reason.paired and result["deep"].reason == result["standard"].reason
    assert result["trajdebug"].decision.step is None
    assert result["standard"].export()["basis"] == 1
    t.linear_error = "branches"
    with pytest.raises(ValueError, match="branches"):
        await runner.evaluate(t, SETTINGS, nodes, {}, {}, complete)
    assert calls == ["scan"]
