"""Root selection for captured executions, independent from the business samples."""

from copy import deepcopy
from dataclasses import replace
import json

import pytest

from test_deepagent import completion, export, span
from test_lightweight import run
from test_root_baseline import configured
from test_step_selection import trace, upstream
from tracelens.diagnosis import arbitration, grounded, lightweight, root_baseline, root_runtime
from tracelens.diagnosis.input import diagnosis_input
from tracelens.diagnosis.root_input import ReviewMessage, review_trace
from tracelens.diagnosis.synthesis import project_synthesis, review_target
from tracelens.evaluation import causal_chain, causal_selection, event_review, event_selection
from tracelens.evaluation import interventions, step_review, step_selection
from tracelens.evaluation.event_explanation import Reason
from tracelens.trajectories.ingest import parse_upload
from tracelens.workflows.discovery.scope import collect_case


def members(step=0, quote="transfer denied"):
    return {name: {
        "algorithm": name,
        "attribution": {"critical_step": step, "summary": "支付请求被拒，转账未完成。"},
        "official_output": {"audit": [], **upstream(step, step)},
        "evidence": [{"step": step, "quote": quote, "original_matched": True, "source_kind": "original"}],
    } for name in ("trajdebug", "agentdebugx", "chief")}


@pytest.mark.parametrize("role,flag,valid", [
    ("tool", True, True), ("tool", False, False), ("tool", None, False),
    ("user", True, False), ("system", True, False),
    ("assistant", False, False), ("assistant", True, True), ("assistant", None, True),
])
def test_step_identity_agrees_for_selection_and_review(role, flag, valid):
    t = trace((role, "transfer denied"))
    t.messages[0].judgable = flag
    assert step_selection.eligible(t, 0) is valid
    assert (arbitration.choices(t, members()) is not None) is valid
    assert grounded.select(t, members(), mode="deep").step == (0 if valid else None)
    view = diagnosis_input(t)
    assert bool(event_review._events(view, [0])[0].get("action")) is valid
    assert json.loads(step_review._independent(view, ""))["history"][0]["can_blame"] is valid
    assert ("[0] action" in step_review._chain(view, "", {})) is valid
    for bad in (False, -1, 1, None, "0"):
        assert not step_selection.eligible(t, bad)
        assert arbitration.choices(t, members(bad)) is None
    t.messages[0].content = "   "
    assert not step_selection.eligible(t, 0)


@pytest.mark.parametrize("mode", ["standard", "deep"])
async def test_only_execution_can_be_localized_and_mined(mode, tmp_path, monkeypatch):
    t = trace(("tool", "transfer denied"), ("tool", "retry not available"))
    t.messages[0].judgable = True
    reports = members()
    original = deepcopy(reports)

    async def unexpected(*args):
        pytest.fail("same-step evidence should be reused")

    monkeypatch.setattr(arbitration, "complete_once", unexpected)
    result = await run(monkeypatch, t, reports, mode=mode, settings=configured(tmp_path))
    assert result["root_review"]["status"] == "completed"
    saved = result["synthesis"]
    assert saved["selection_policy"] == "r107" and saved["critical_step"] == 0
    assert saved["evidence"][0]["quote"] == "transfer denied"
    assert project_synthesis(result)["synthesis"] == saved
    assert review_target(result)[0]["critical_step"] == 0
    data = {**t.model_dump(), "agent_identity": {"name": "payments"}}
    assert collect_case(data, result, {})[0] == "included"
    assert reports == original


async def test_fallback_retains_opted_in_execution_but_not_observation(tmp_path, monkeypatch):
    t = trace(("tool", "transfer denied"))
    settings = configured(tmp_path)
    t.messages[0].judgable = True

    async def rejected(*args):
        raise root_runtime._StopReview

    monkeypatch.setattr(root_baseline, "select", rejected)
    result = await run(monkeypatch, t, members(), settings=settings)
    assert result["synthesis"]["critical_step"] == 0
    t.messages[0].judgable = None
    empty = await run(monkeypatch, t, members(), settings=settings)
    saved = empty["synthesis"]
    assert saved["critical_step"] is None and "采集" in saved["summary"]
    assert not saved["evidence"] and collect_case(t.model_dump(), empty, {})[0] == "missing_step"
    t.messages[0].judgable = True
    invalid = await lightweight.synthesize(t, members(8), settings, mode="standard")
    assert invalid["critical_step"] is None and "单项报告" in invalid["summary"]
    assert lightweight.project(saved, step_count=1) == saved


def captured():
    payload = export([
        span("outer", "AGENT", 0, 12, request={"message": "Check balance"},
             response={"info": json.dumps({"finish": "content-filter"}), "parts": json.dumps([])}),
        span("helper", "LLM", 1, 2, parent="outer", response=completion("", "ai_security_guard_input")),
        span("main", "STEP", 3, 10, parent="outer"),
        span("call", "LLM", 4, 8, parent="main", request={"messages": [
            {"role": "system", "content": "apply_patch transfer denied ai_security_guard_input"},
            {"role": "user", "content": "Check balance"},
        ]}, response=completion("", "ai_security_guard_input")),
    ])
    [t] = parse_upload(json.dumps(payload).encode(), "capture.json")
    return t


def test_span_separates_auxiliary_and_copied_input_from_execution():
    t = captured()
    snapshot = t.model_dump()
    view = review_trace(t)
    assert not step_selection.eligible(view, 0)
    assert not event_review.action(view, 0)
    assert "transfer denied" not in event_review.action(view, 1)
    assert "transfer denied" in event_review.parts(view.messages[1])[0]
    assert not interventions.edits(view) and not event_selection.landmarks(view).edits
    assert causal_chain.describe(view, 1).kind == "tool"
    refs = root_runtime._refs(view, Reason(1, "No balance", quotes=("ai_security_guard_input",)))
    assert len(refs) == 1 and refs[0]["start"] == t.messages[1].content.rindex("ai_security_guard_input")
    assert not root_runtime._refs(view, Reason(1, "Wrong", quotes=("transfer denied",)))
    assert t.model_dump() == snapshot


def test_preliminary_guess_cannot_duplicate_a_vote_against_cited_execution():
    view = review_trace(captured())
    report = members(1, "ai_security_guard_input")["agentdebugx"]
    report["official_output"]["audit"] = [{"stage": "global_read", "payload": {"step_index": 3, "event_id": "step-3"}}]
    assert step_selection.agentdebugx(view, report).step == 1
    report["evidence"][0]["quote"] = "transfer denied"
    assert step_selection.agentdebugx(view, report).step == 3


def test_only_a_verified_related_execution_can_displace_a_tool_request():
    t = trace("request transfer", ("tool", "transfer denied"), ("tool", "credit unchanged"))
    t.messages[0] = ReviewMessage(step=0, content="request transfer", role="assistant", tool_request=True)
    t.messages[1] = ReviewMessage(step=1, content="transfer denied", role="tool", judgable=True, execution_error=True)
    pick = event_selection.Decision(0, "kept", (0, 1))
    proof = event_review.Finding(1, "transfer denied", "denied", "no credit", 2, "credit unchanged", "execution", "high")
    shared = causal_selection.Shared(event_selection.landmarks(t), (), (proof,))
    owner = root_baseline._execution_owner
    assert owner(t, pick, shared) == pick
    t.messages[0].parent_step = 1
    assert owner(t, pick, shared).step == 1
    for checks in ((), (replace(proof, confidence="medium"),), (proof, replace(proof, kind="decision"))):
        assert owner(t, pick, replace(shared, checks=checks)) == pick
    assert owner(t, replace(pick, candidates=(0,)), shared).step == 0
    t.messages[1].execution_error = False
    assert owner(t, pick, shared) == pick


def test_cited_execution_cannot_lose_to_a_step_without_an_action_quote():
    t = trace("request transfer", ("tool", "transfer denied"))
    t.messages[1] = ReviewMessage(step=1, content="transfer denied", role="tool", judgable=True, execution_error=True)
    shared = causal_selection.Shared(event_selection.landmarks(t), (), ())
    picks = {"agentdebugx": event_selection.Decision(0, "kept", (0,)),
             "chief": event_selection.Decision(1, "kept", (1,))}
    reasons = {"agentdebugx": Reason(0, "Unverified"), "chief": Reason(1, "Failed", quotes=("transfer denied",))}
    assert root_baseline._combine(t, shared, picks, reasons, 0, "standard").step == 1
    reasons["agentdebugx"] = Reason(0, "Earlier decision", quotes=("request transfer",))
    assert root_baseline._combine(t, shared, picks, reasons, 0, "standard").step == 0
    assert picks["agentdebugx"].step == 0


async def test_input_quote_on_its_own_never_confirms_an_execution(tmp_path, monkeypatch):
    t = captured()
    view = review_trace(t)
    settings = configured(tmp_path)
    guess = Reason(1, "unsupported", quotes=("transfer denied",))
    pick = event_selection.Decision(1, "kept", (1,))
    reports = members(1)
    projected = root_runtime._project(view, reports["agentdebugx"], pick, guess)
    assert lightweight.needs_explanation(projected) and not projected["evidence"]
    result = root_baseline.Result({n: pick for n in reports}, {n: guess for n in reports}, pick)
    saved = root_runtime._synthesis(view, settings, "standard", result, reports)
    assert saved["critical_step"] == 1 and "diagnosis" not in saved and not saved["evidence"]
    bad = dict(step=1, start=t.messages[1].content.index("transfer denied"), original_matched=True,
               quote="transfer denied")

    def pending(*args):
        return dict(status="reused", cause="unsupported", evidence=[bad], calls=0, requests=0), None

    monkeypatch.setattr(lightweight.guarded, "prepare_fixed", pending)
    fallback = await lightweight.synthesize(t, reports, settings, mode="standard")
    assert fallback["critical_step"] == 1 and "diagnosis" not in fallback and not fallback["evidence"]


def test_captured_input_cannot_supply_a_review_proposal():
    t = review_trace(captured())
    proposal = dict(status="done", output=dict(step=1, quote="transfer denied", fault="unsafe", impact="rejected"))
    assert step_selection._proposal(t, proposal) is None
    proposal["output"]["quote"] = "ai_security_guard_input"
    assert step_selection._proposal(t, proposal) == 1
