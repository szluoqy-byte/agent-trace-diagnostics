"""Offline post-processing after R7. The caller supplies only completed reports and their aligned claims."""

from dataclasses import asdict, dataclass

from tracelens.diagnosis.modes import MODE_ENGINES
from tracelens.diagnosis.input import require_linear_diagnosis

from . import action_contrast as contrast
from . import event_explanation as explanation
from . import event_review as review
from . import event_selection as selection
from . import step_selection as r7

ENGINES = ("trajdebug", "agentdebugx", "chief")
MODES = ("standard", "deep")


@dataclass(frozen=True)
class Result:
    decision: selection.Decision
    reason: explanation.Reason

    def export(self):
        return dict(**asdict(self.reason), route=self.decision.route, candidates=self.decision.candidates)


def _heads(trace, reports, reviews):
    raw = reports.get("trajdebug", {}).get("official_output") or {}
    return dict(trajdebug=r7.trajdebug(trace, raw, reviews).step,
                agentdebugx=r7.agentdebugx(trace, reports.get("agentdebugx", {})).step,
                chief=(reports.get("chief", {}).get("attribution") or {}).get("critical_step"))


def _needs(trace, anchors, scan, heads, claims):
    shared = selection.verification(trace, anchors, scan)
    if shared:
        yield shared
    for name in ("trajdebug", "agentdebugx"):
        step = heads[name]
        existing = explanation.from_claim(trace, step, claims.get(name, {}))
        if step is None or existing.cause or step in shared or any(f.step == step for f in scan):
            continue
        yield (step,)


async def evaluate(trace, settings, reports, reviews, claims, complete, *, native_td=None):
    """Replay all five variants on a single trace; no grading fields or persistent task writes.

    complete(stage, body) returns the parsed step_review response. Reports contain
    native TrajDebug and the workbench AX/CH reports. Claims are R7 step/cause/quotes
    projections (optional for combined modes). No engine reads another's claims.
    """
    if trace.outcome != "failed" or not any(reports.get(k) for k in ENGINES):
        return {}
    require_linear_diagnosis(trace)
    heads = _heads(trace, reports, reviews)
    for name in ENGINES:
        if name in claims:
            supplied = claims[name].get("step")
            if supplied != heads[name] or supplied is not None and type(supplied) is not int:
                raise ValueError("Stale single-engine step")
    anchors = selection.landmarks(trace)
    raw = review.request(trace, settings)
    answer = await complete("scan", raw) if raw else None
    scan, leads = review.findings(trace, answer), review.leads(trace, answer)
    # A second reading is useful for distinct revisions and for a decision
    # forwarded verbatim. A generic long conversation only needs the first pass.
    needs_contrast = bool(anchors.edits) or any(
        selection.relayed(trace, f.step, f.step + 1) for f in scan
    )
    packet = contrast.packet(trace, settings, anchors, scan) if needs_contrast else None
    comparisons = contrast.read(trace, packet, await complete("contrast", packet.body)) if packet else ()
    additional = tuple(c.finding for c in comparisons)
    checks = {}
    for focus in dict.fromkeys(_needs(trace, anchors, scan, heads, claims)):
        body = review.request(trace, settings, focus=focus)
        if body:
            answer = await complete("verify", body)
            checks[focus] = review.findings(trace, answer, focus=focus)

    shared = checks.get(selection.verification(trace, anchors, scan), ())
    singles, results = {}, {}
    for name in ENGINES:
        choice = selection.choose(trace, name, reports.get(name, {}), heads[name],
                                  reviews if name == "trajdebug" else {}, anchors, scan, shared, comparisons,
                                  leads_only=leads)
        singles[name] = choice
        originals = [claims.get(name, {})]
        if name == "trajdebug" and native_td:
            originals.append(native_td)
        extra = checks.get((heads[name],), ()) if name != "chief" and not originals[0].get("cause") else ()
        reason = explanation.explain(trace, choice.step, originals=originals,
                                     findings=scan + shared + extra + additional,
                                     reviews=reviews if name == "trajdebug" else None)
        results[name] = Result(choice, reason)

    for mode in MODES:
        pick = selection.combine(trace, reports, singles, anchors, scan + shared + additional, mode=mode)
        members = MODE_ENGINES[mode]
        current = [results[e].reason for e in ENGINES if e in members and singles[e].step == pick.step]
        prior = explanation.from_claim(trace, pick.step, claims.get(mode, {}))
        best = max([prior, *current], key=explanation.rank)
        results[mode] = Result(pick, best)
    return results
