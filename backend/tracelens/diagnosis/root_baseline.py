"""R107 selection on a single execution of each requested workbench engine.

Only the unlabelled event timeline is shared. Each engine supplies its own
original and localized views from the same run. No experiment data is read.
"""

from dataclasses import asdict, dataclass, replace

from tracelens.evaluation import action_contrast, action_owner, causal_chain, causal_replay
from tracelens.evaluation import causal_selection, chain_recall, event_explanation, event_review
from tracelens.evaluation import event_selection, interventions, step_review, step_selection

from .evidence import root_evidence
from .root_input import ReviewMessage, enclosed_by, execution_error
from .root_weights import WEIGHTS

VERSION = "r107"
RANKING = causal_selection.VERSIONS[50]
OWNERSHIP = action_owner.VERSIONS[61]
RECALL = chain_recall.VERSIONS[107]


@dataclass(frozen=True)
class Result:
    decisions: dict[str, event_selection.Decision]
    reasons: dict[str, event_explanation.Reason]
    combined: event_selection.Decision | None


def _record(trace, name, report, previous, checks, reviews):
    attr = report["attribution"]
    step = attr.get("critical_step")
    output = report["official_output"]
    original = report if name == "trajdebug" else output
    native = dict(step=step, cause=attr.get("summary"), source="original",
                  quotes=[ref["quote"] for ref in root_evidence(report) if ref.get("quote")])
    if name == "trajdebug":
        # The platform sometimes projects a tool receipt to the preceding action.
        # Keep that display projection separate from the actual upstream vote.
        raw_step = (output.get("critical_error") or {}).get("unified_critical_step")
        if raw_step != step:
            native = dict(step=raw_step)
    reason = event_explanation.explain(
        trace, previous.step, originals=[native], findings=checks,
        reviews=reviews if name == "trajdebug" else None,
    )
    prior = dict(**asdict(reason), candidates=previous.candidates)
    return causal_selection.Record(name, native, prior, original, report)


async def _read_actions(trace, settings, complete):
    anchors = event_selection.landmarks(trace)
    body = event_review.request(trace, settings)
    answer = await complete("scan", body) if body else None
    scan = event_review.findings(trace, answer)
    focus = event_selection.verification(trace, anchors, scan)
    body = event_review.request(trace, settings, focus=focus) if focus else None
    verified = event_review.findings(trace, await complete("verify", body), focus=focus) if body else ()
    contrasts = ()
    if anchors.edits or any(event_selection.relayed(trace, f.step, f.step + 1) for f in scan):
        packet = action_contrast.packet(trace, settings, anchors, scan)
        if packet:
            contrasts = action_contrast.read(trace, packet, await complete("contrast", packet.body))
    checks = scan + verified + tuple(c.finding for c in contrasts)
    shared = causal_selection.Shared(anchors, interventions.edits(trace), checks)
    return shared, scan, verified, contrasts, event_review.leads(trace, answer)


async def _previous(trace, settings, reports, complete):
    shared, scan, verified, contrasts, leads = await _read_actions(trace, settings, complete)
    decisions, records, reviews = {}, {}, {}
    for name, report in reports.items():
        if name == "trajdebug":
            output = report["official_output"]
            plan = step_selection.plan(trace, output)
            for view in plan.views() if plan else ():
                body = step_review.request(trace, output, settings, view)
                if body:
                    reviews[view] = await complete(view, body)
            head = step_selection.trajdebug(trace, output, reviews).step
        elif name == "agentdebugx":
            head = step_selection.agentdebugx(trace, report).step
        else:
            head = report["attribution"].get("critical_step")
        pick = event_selection.choose(trace, name, report, head, reviews if name == "trajdebug" else {},
                                      shared.anchors, scan, verified, contrasts, leads_only=leads)
        decisions[name] = pick
        records[name] = _record(trace, name, report, pick, shared.checks, reviews)
    return shared, decisions, records, reviews


async def _links(trace, settings, path, shared, complete):
    if chain_recall.review_needed(trace, RECALL, path, shared):
        packet = causal_chain.packet(trace, settings, requested=True)
        if packet:
            return causal_chain.read(trace, packet, await complete("timeline", packet.body))
    return ()


async def _expanded(trace, settings, shared, complete):
    packet = causal_replay.packet(trace, settings)
    if not packet:
        return shared
    answer = await complete("causal", packet.body)
    first, other = causal_replay.read(trace, packet, answer)
    lead = causal_replay.nomination(trace, packet, answer)
    return replace(shared, replay=causal_selection.Review(first, other, lead))


def _execution_owner(trace, pick, shared):
    """Distinguish issuing a request from the failure of its execution."""
    if pick.step is None or shared.changes:
        return pick
    selected = trace.messages[pick.step]
    if not isinstance(selected, ReviewMessage) or not selected.tool_request:
        return pick
    # Only the independent, two-quote review can disambiguate. A status code
    # alone cannot displace a decision or a competing causal explanation.
    if len(shared.checks) != 1:
        return pick
    proof = shared.checks[0]
    if (proof.confidence == "high" and proof.kind == "execution"
            and proof.step in pick.candidates and proof.step > pick.step
            and (proof.basis == pick.step or enclosed_by(trace, pick.step, proof.step))
            and execution_error(trace.messages[proof.step])):
        return event_selection.Decision(proof.step, "verified_execution", pick.candidates)
    return pick


def _choose(trace, record, shared, view, path, links, pairs):
    name = record.engine
    features = causal_selection.signals(trace, record, view)
    ranked = causal_selection.decide(trace, record, view, features, WEIGHTS[name], RANKING)
    owner = action_owner.adjust(trace, shared, asdict(ranked), pairs, OWNERSHIP)
    evidence = chain_recall.collect(trace, name, record.report, record.previous, asdict(owner),
                                    shared, path, links)
    pick = chain_recall.select(evidence, shared, path, links, RECALL,
                               long=len(trace.messages) > event_review.LONG)
    return _execution_owner(trace, pick, shared)


async def _explain(trace, settings, record, view, reviews, links, step, complete):
    # Wait for the final owner. Do not pay to explain a displaced intermediate choice.
    reason = causal_selection.reason(trace, step, record, view, RANKING, reviews=reviews)
    if step is None:
        return reason
    if not reason.paired:
        linked = chain_recall._reason(trace, step, {}, record, view, links)
        if linked.paired:
            reason = linked
    if causal_selection.needs_explanation(reason, RANKING, record):
        body = interventions.explanation_request(trace, settings, step)
        if body:
            answer = await complete("explain", body)
            reason = causal_selection.reason(trace, step, record, view, RANKING, reviews=reviews, extra=answer)
    return reason


def _combine(trace, shared, decisions, reasons, earlier, mode):
    # The transcript ranking predates execution events. A claim supported only
    # by the incoming request must not displace a cited execution failure.
    cited = {name for name, reason in reasons.items() if reason.step is not None
             and reason.step == decisions[name].step and reason.cause and reason.quotes}
    if any(execution_error(trace.messages[decisions[name].step]) for name in cited):
        decisions = {name: d if name in cited else replace(d, step=None) for name, d in decisions.items()}
    return chain_recall.combine(trace, shared, decisions, earlier, mode)


async def select(trace, settings, reports, mode, complete):
    """Operate only on successful in-scope reports, without promoting failed engines."""
    shared, previous, records, reviews = await _previous(trace, settings, reports, complete)
    path = chain_recall.index(trace)
    links = await _links(trace, settings, path, shared, complete)
    pairs = action_owner.pairs(trace)
    decisions, reasons = {}, {}
    expanded = None
    for name, record in records.items():
        view = shared
        if causal_selection.active_view(trace, record, shared, RANKING.view) == "raw":
            if expanded is None:
                expanded = await _expanded(trace, settings, shared, complete)
            view = expanded
        pick = decisions[name] = _choose(trace, record, shared, view, path, links, pairs)
        reasons[name] = await _explain(trace, settings, record, view, reviews, links, pick.step, complete)

    combined = None
    if mode in ("standard", "deep"):
        earlier = event_selection.combine(trace, reports, previous, shared.anchors, shared.checks, mode=mode)
        combined = _combine(trace, shared, decisions, reasons, earlier.step, mode)
    return Result(decisions, reasons, combined)
