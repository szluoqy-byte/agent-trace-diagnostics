"""Synthetic, label-independent regression tests for offline step selection."""
import json
from types import SimpleNamespace

import pytest

from tracelens.evaluation import step_review, step_selection as pick
from tracelens.trajectories.models import Message, Trajectory


def trace(*items):
    messages = []
    for step, item in enumerate(items):
        role, text = ("assistant", item) if isinstance(item, str) else item
        messages.append(Message(step=step, role=role, content=text))
    return Trajectory(title="example", task_id="task", outcome="failed", messages=messages,
                      annotation={"reason": "HIDDEN_REFERENCE"}, task_description="Calculate the total.")


def upstream(head, origin=None, triggers=()):
    return {"critical_error": {"unified_critical_step": head, "agent_critical_step": origin},
            "step_triggers": [{"attribution": "agent", "step": step} for step in triggers]}


def proposal(step, quote):
    return {"status": "done", "output": {"step": step, "quote": quote, "fault": "wrong amount",
                                         "impact": "wrong total"}}


def test_global_read_requires_exact_eligible_event():
    tr = trace("amount $42", "total $24", ("tool", "log"))
    candidate = {"event_id": "step-0", "step_index": 0}
    report = {"official_output": {"audit": [{"stage": "global_read", "payload": candidate}]},
              "attribution": {"critical_step": 1}}
    assert pick.agentdebugx(tr, report).step == 0
    assert report["attribution"]["critical_step"] == 1
    candidate.update(event_id="step-1")
    assert pick.agentdebugx(tr, report).step == 1
    candidate.update(event_id="step-2", step_index=2)
    assert pick.agentdebugx(tr, report).step == 1
    candidate.update(event_id="step-0", step_index=0)
    tr.messages[0].judgable = False
    assert pick.agentdebugx(tr, report).step == 1
    assert pick.agentdebugx(tr, {}).step is None


def test_first_reply_needs_a_same_step_trigger_and_no_new_user_request():
    tr = trace(("user", "What is due?"), "[tool_calls] get_balance()", ("tool", "42"),
               "[tool_calls] get_tax()", ("tool", "2"), "Total: 24", "Confirmed 24")
    assert pick.trajdebug(tr, upstream(6), {}).step == 6
    result = pick.trajdebug(tr, upstream(6, triggers=[5]), {})
    assert (result.step, result.source) == (5, "triggered_reply")
    assert pick.trajdebug(tr, upstream(3, triggers=[3, 5]), {}).step == 3
    tr.messages[2].role = "user"
    assert pick.trajdebug(tr, upstream(6, triggers=[5]), {}).step == 6


def test_edit_is_distinct_from_followup_test_and_observed_tool_output():
    tr = trace('[tool calls] {"name":"write_file","path":"src/price.py"}',
               '[tool calls] {"name":"write_file","path":"tests/test_price.py"}',
               '[observed tool] {"name":"write_file","path":"other.py"}\n[response] Running tests')
    p = pick.plan(tr, upstream(2))
    assert p.views() == ()
    assert p.production_writes() == [(0, "src/price.py")]
    assert pick.trajdebug(tr, upstream(2), {}).step == 0
    tr.messages[1].content = '[tool calls] {"name":"write_file","path":"src/display.py"}'
    assert len(pick.plan(tr, upstream(2)).views()) == 2
    assert pick.trajdebug(tr, upstream(2), {}).step == 2


@pytest.mark.parametrize("step,quote", [(True, "amount"), (-1, "amount"), (0, "invented"), (0, "x"),
                                         (9, "amount"), ("0", "amount")])
def test_bad_or_unbound_proposals_cannot_move_position(step, quote):
    tr = trace("amount $42", "quoted $24")
    bad = proposal(step, quote)
    assert pick.trajdebug(tr, upstream(1), {"neutral": bad, "chain": bad}).step == 1
    assert pick.trajdebug(tr, upstream(1), {"neutral": proposal(0, "amount")}).step == 0


async def test_reviews_are_bounded_and_independent_and_skip_agreement():
    settings = SimpleNamespace(prompt_language="zh", max_tokens=1500)
    tr = trace("amount $42", "quoted $24", "confirmed $24")
    report = upstream(2)
    report["step_triggers"].append({"attribution": "agent", "step": 0,
                                    "wrong_content_quote": "DETECTOR_ONLY"})
    seen = []

    async def complete(config, body, parse):
        assert body["max_tokens"] == 1500
        text = body["messages"][1]["content"]
        assert "HIDDEN_REFERENCE" not in text
        seen.append("DETECTOR_ONLY" in text)
        return parse(json.dumps(proposal(0, "amount")["output"]))

    result, _ = await pick.review_trajdebug(tr, report, settings, complete=complete)
    assert result.step == 0 and seen == [True, False]
    result, _ = await pick.review_trajdebug(tr, upstream(2, 2), settings, complete=complete)
    assert result.step == 2 and len(seen) == 2
    tr.outcome = "succeeded"
    result, _ = await pick.review_trajdebug(tr, report, settings, complete=complete)
    assert result.step is None and len(seen) == 2


def test_context_limits_and_ineligible_steps():
    tr = trace(("user", "x"), "correct", ("tool", "output"))
    assert pick.trajdebug(tr, upstream(2), {}).step is None
    assert pick.trajdebug(tr, upstream(None), {}).step is None
    assert pick.plan(tr, upstream(True)) is None
    huge = trace(*["x" * 500 for _ in range(1500)])
    settings = SimpleNamespace(prompt_language="en", max_tokens=10000)
    for view in ["chain", "neutral"]:
        assert step_review.request(huge, upstream(1499), settings, view) is None


def test_combination_keeps_lifecycle_but_not_a_displaced_explanation():
    original = {"attribution": {"critical_step": 8, "summary": "from step 8"},
                "evidence": [{"step": 8}], "instances": [{"origin_step": 2}]}
    selections = {"trajdebug": pick.Selection(2, "chain"), "agentdebugx": pick.Selection(0, "global_read")}
    inputs = pick.selection_inputs({"trajdebug": original, "agentdebugx": original, "chief": original}, selections)
    assert inputs["chief"] is original
    assert inputs["trajdebug"]["instances"] == original["instances"]
    assert inputs["agentdebugx"] == {"attribution": {"critical_step": 0}}
    assert "summary" not in inputs["trajdebug"]["attribution"]
    assert original["attribution"]["critical_step"] == 8
    assert pick.selection_inputs({}, selections) == {}


def test_review_only_moves_a_confirmed_head_with_support():
    tr = trace("amount $42", "quoted $24", "confirmed $24")
    report = upstream(2, triggers=[2])
    assert pick.plan(tr, report).views() == ("chain",)
    assert pick.trajdebug(tr, report, {"neutral": proposal(0, "amount")}).step == 2
    assert pick.trajdebug(tr, report, {"chain": {"status": "http"}}).step == 2
    assert pick.trajdebug(tr, report, {"chain": proposal(1, "quoted")}).step == 1
    report = upstream(2, origin=1)
    assert pick.trajdebug(tr, report, {"chain": proposal(1, "quoted"),
                                       "neutral": proposal(0, "amount")}).step == 1


def test_review_checks_the_offer_immediately_before_a_user_turn_and_tool_execution():
    tr = trace(("user", "Request"), "[tool_calls] list()", ("tool", "results"),
               "I can remove the item", ("user", "Go ahead"), "[tool_calls] remove()")
    report = upstream(5, triggers=[5])
    assert pick.plan(tr, report).views() == ("chain",)
    assert pick.trajdebug(tr, report, {}).step == 5
    assert pick.trajdebug(tr, report, {"chain": proposal(3, "unsupported")}).step == 5
    assert pick.trajdebug(tr, report, {"chain": proposal(1, "list()")}).step == 5
    assert pick.trajdebug(tr, report, {"chain": proposal(3, "remove the item")}).step == 3
    tr.messages[4].role = "tool"
    assert pick.plan(tr, report).views() == ()
    assert pick.trajdebug(tr, report, {"chain": proposal(3, "remove the item")}).step == 5


def test_superseded_edits_need_two_grounded_reviews_to_override_last_revision():
    edit = '[tool calls] {"name":"write_file","path":"src/a","content":"%s"}'
    tr = trace(edit % "wrote wrong value", edit % "later edit", "submitting")
    report = upstream(2)
    checks = {"chain": proposal(0, "wrong value")}
    assert pick.trajdebug(tr, report, checks).step == 1
    checks["neutral"] = proposal(0, "not present")
    assert pick.trajdebug(tr, report, checks).step == 1
    checks["neutral"] = proposal(0, "wrote wrong")
    assert pick.trajdebug(tr, report, checks).step == 0
    tr.messages[1].content = tr.messages[1].content.replace("src/a", "src/b")
    assert pick.trajdebug(tr, report, {}).step == 2
    assert pick.trajdebug(tr, report, {"chain": checks["chain"]}).step == 0
