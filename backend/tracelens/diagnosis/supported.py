"""Offline synthesis with the frozen deep selector and an evidence gate before generation."""

from . import explanation
from .arbitration import complete_once
from .grounded import select
from .modes import MODE_ENGINES


def has_lead(facts):
    """A single unanchored final summary is not enough to ask for a new causal claim."""
    hints = facts.hypotheses
    if "chief.issue" in hints or "trajdebug.error" in hints:
        return True
    summaries = [value for key, value in hints.items() if key.endswith(".summary")]
    return bool(summaries and facts.extracts) or len(set(summaries)) > 1


def prepare(trace, reports, settings, *, mode, explain=True):
    """Return a local decision or a single request with the exact source spans used for validation."""
    pick = select(trace, reports, mode=mode)
    base = dict(critical_step=pick.step, route=pick.route, single_engine=pick.single_engine, calls=0, requests=0)
    if pick.step is None:
        return dict(base, status="unavailable"), None
    scoped = {name: reports[name] for name in MODE_ENGINES[mode] if name in reports}
    facts = explanation.collect(trace, scoped, pick.step)
    if facts.reusable:
        return {**base, **max(facts.reusable, key=lambda item: len(item["evidence"]))}, None
    return prepare_request(trace, base, facts, settings, explain=explain)


def prepare_request(trace, base, facts, settings, *, explain):
    """A single bounded explanation, only when there is an independent basis."""
    if not explain or not has_lead(facts):
        return dict(base, status="step_only"), None
    step = base["critical_step"]
    body, refs = explanation.request(trace, step, facts, settings)
    if not any(ref["step"] != step for ref in refs):
        return dict(base, status="step_only"), None
    return dict(base, hints=list(facts.hypotheses)), (body, refs)


async def synthesize(trace, reports, settings, *, mode, explain=True):
    """Replayable model boundary. Preserve the selected position even on abstention."""
    base, pending = prepare(trace, reports, settings, mode=mode, explain=explain)
    if not pending:
        return base
    body, refs = pending
    answer = await complete_once(settings, body, lambda raw: explanation.checked(raw, base["critical_step"], refs))
    return {**base, **answer}
