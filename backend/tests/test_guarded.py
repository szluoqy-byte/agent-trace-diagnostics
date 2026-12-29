"""The conservative variant admits evidence without assuming that the source is wrong."""
from copy import deepcopy
import json

import pytest

from test_trajdebug import provider
from test_upstream import chain
from tracelens.config import Settings
from tracelens.diagnosis import guarded, supported, upstream


@pytest.mark.parametrize("score,position", [(0.2, 3), (None, 3), (True, 3), (0.9, 1), (0.95, 1)])
def test_new_candidate_needs_comparable_impact_to_replace_the_original(score, position):
    tr, reports, rows = chain()
    rows[0]["impact"]["impact_score"] = score
    original = deepcopy(reports)
    candidate = upstream.select(tr, reports, mode="standard")
    conservative = guarded.select(tr, reports, mode="standard")
    assert conservative.alternatives == candidate.alternatives
    assert candidate.pick.step == 1 and conservative.pick.step == position
    assert guarded.select(tr, reports, mode="deep").pick.step == 3
    assert reports == original


def test_prevent_using_the_title_as_evidence_of_an_action_outside_the_quote():
    tr, reports, rows = chain()
    reports["trajdebug"] = {"attribution": {"critical_step": 3, "summary": "Used OrderHistory and called `issueRefund`"}}
    tr.messages[3].content = "Examined OrderHistory. " + "X" * 900 + " issued a payment via issueRefund."
    rows[2]["data_issue"]["explanation"] = "OrderHistory lacks authorization."
    base, req = guarded.prepare(tr, reports, None, mode="deep", explain=False)
    assert req is None and base["status"] == "step_only"
    tr.messages[3].content = "Examined OrderHistory. Called issueRefund without approval."
    base, req = guarded.prepare(tr, reports, None, mode="deep", explain=False)
    assert req is None and base["attachment"] == "shared_terms" and base["calls"] == 0


@pytest.mark.parametrize("response,status", [
    ({}, "abstained"),
    (dict(action=0, basis=1, cause="The agent refunded without consent, bypassing the approval check."), "explained"),
    (dict(action=1, basis=0, cause="Mismatched"), "unbound"),
    (dict(action=0, basis=2, cause="Changing step", step=3), "format"),
])
async def test_explaining_a_new_candidate_is_bounded_and_cannot_change_steps(tmp_path, provider, response, status):
    tr, reports, rows = chain()
    rows[0]["impact"]["impact_score"] = 0.95
    reports["trajdebug"] = {"attribution": {"critical_step": 1, "summary": "EXCLUDED"}}
    endpoint, calls, state = provider
    state["extra_reply"] = lambda _: response
    settings = Settings(model="mock", base_url=endpoint, data_dir=tmp_path, prompt_language="en")
    skipped = await guarded.synthesize(tr, reports, settings, mode="standard", explain=False)
    assert skipped["calls"] == 0 and skipped["status"] == "step_only"
    out = await guarded.synthesize(tr, reports, settings, mode="standard")
    assert out["critical_step"] == 1 and len(calls) == out["calls"] == out["requests"] == 1
    assert out["status"] == status
    msg = calls[0]["request"]["messages"]
    payload = json.loads(msg[1]["content"])
    assert "EXCLUDED" not in str(payload) and "SECRET_GOLD" not in str(payload)
    assert payload["step"] == 1 and "step 2" in str(payload["hints"])
    assert "step 3" not in str(payload["hints"])
    assert ("cause" in out) == (status == "explained")


def test_unchanged_candidate_uses_identical_model_request_and_spans():
    tr, reports, _ = chain()
    s = Settings()
    for mode in ("standard", "deep"):
        assert guarded.prepare(tr, reports, s, mode=mode) == supported.prepare(tr, reports, s, mode=mode)
    tr.outcome = "unknown"
    assert guarded.prepare(tr, reports, s, mode="standard")[0]["status"] == "unavailable"
