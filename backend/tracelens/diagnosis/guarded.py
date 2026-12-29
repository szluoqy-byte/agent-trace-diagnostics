"""Conservative offline variant: dominance before promotion, literal coverage before local reuse."""
from dataclasses import replace
import re

from tracelens.model_runtime.prompt_language import normalize_prompt_language

from . import corroboration, explanation, grounded, supported, upstream
from .arbitration import complete_once
from .modes import MODE_ENGINES


def select(trace, reports, *, mode):
    proposal = upstream.select(trace, reports, mode=mode)
    if not proposal.alternatives:
        return proposal
    # A dependence is also consistent with correct data being misused downstream.
    # Retain weakly supported alternatives for comparison, not automatic selection.
    for candidate in proposal.alternatives:
        if candidate.promotion and candidate.comparable_impact:
            return replace(proposal, pick=grounded.Pick(candidate.step, candidate.promotion))
    return replace(proposal, pick=grounded.select(trace, reports, mode=mode))


def _covers_literals(item):
    # A title in the introduction is not evidence of a specific operation elsewhere.
    fragment = item["evidence"][0]["quote"]
    literals = re.findall(r'["“`「]([^"”`」\n]{2,120})["”`」]', item["cause"])
    return all(phrase in fragment for phrase in literals)


def _extra_request(trace, reports, step, facts, settings):
    issues = upstream._issues(trace, reports["chief"])
    issue = issues[step]["data_issue"]
    facts.hint("chief.item", (issue.get("data_item") or "")[:100])
    # Use a confirmed forward consumer as a search hint, never as a quote or a new root.
    for pos in sorted(issues):
        if pos > step and issues[pos]["data_issue"]["source_step"] == step:
            facts.hint("chief.consumer", f"step {pos} – " + issues[pos]["data_issue"]["explanation"][:130])
            facts.links.insert(0, (pos, ""))
            break
    hits = corroboration._matches(trace.messages[step].content, corroboration._terms(issue.get("data_item") or ""))
    if hits:
        facts.extracts.append(next(iter(hits)))
    body, refs = explanation.request(trace, step, facts, settings)
    zh = normalize_prompt_language(settings.prompt_language) == "zh"
    body["messages"][0]["content"] += (
        "本步可能是上游。只有当本步自身引入错误且后续依赖它时才解释。正确资料被下游误用时应放弃。"
        "正文直接说动作和影响，不写片段编号。" if zh else
        " This may be upstream. Explain only a fault introduced here and used downstream. Abstain if correct data "
        "was misused later. Describe the action and impact without excerpt IDs in the prose."
    )
    return body, refs


def prepare(trace, reports, settings, *, mode, explain=True):
    decision = select(trace, reports, mode=mode)
    step = decision.pick.step
    base = dict(critical_step=step, route=decision.pick.route, single_engine=decision.pick.single_engine,
                calls=0, requests=0)
    if step is None:
        return dict(base, status="unavailable"), None
    scoped = {name: reports[name] for name in MODE_ENGINES[mode] if name in reports}
    facts = explanation.collect(trace, scoped, step)
    if step == decision.incumbent:
        # Same inputs as the lightweight control. Reconstruct a passage only when the
        # same action and details can be located, with no cross-step cause stitching.
        if facts.reusable:
            native = max(facts.reusable, key=lambda item: len(item["evidence"]))
            return {**base, **corroboration._extend(trace.messages[step], native)}, None
        item = corroboration._reattach(trace, scoped, facts, step)
        if item and item["attachment"] == "shared_terms" and _covers_literals(item):
            return {**base, **item}, None
        return supported.prepare(trace, scoped, settings, mode=mode, explain=explain)
    if not explain:
        return dict(base, status="step_only"), None
    body, refs = _extra_request(trace, scoped, step, facts, settings)
    if not any(r["step"] != step for r in refs):
        return dict(base, status="step_only"), None
    return dict(base, hints=list(facts.hypotheses)), (body, refs)


async def synthesize(trace, reports, settings, *, mode, explain=True):
    base, pending = prepare(trace, reports, settings, mode=mode, explain=explain)
    if pending is None:
        return base
    body, refs = pending
    answer = await complete_once(settings, body, lambda text: explanation.checked(text, base["critical_step"], refs))
    return {**base, **answer}
