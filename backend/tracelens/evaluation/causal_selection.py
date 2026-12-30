"""Offline challenger selection. One independent ballot per engine, one unlabelled common view."""

from dataclasses import asdict, dataclass, replace
from math import log1p
import re

from tracelens.diagnosis.modes import MODE_ENGINES

from . import causal_replay as replay, event_explanation as explanation, event_review as events
from . import event_selection as selection, interventions, step_selection
from .intervention_rank import ordered, score


@dataclass(frozen=True)
class Review:
    first: replay.Evidence | None = None
    other: replay.Evidence | None = None
    lead: int | None = None


@dataclass(frozen=True)
class Record:
    engine: str
    native: dict
    previous: dict
    original_report: dict
    report: dict
    recovery: Review = Review()


@dataclass(frozen=True)
class Shared:
    anchors: selection.Landmarks
    changes: tuple[interventions.Edit, ...]
    checks: tuple[events.Finding, ...]
    replay: Review = Review()
    revisions: Review = Review()


def _usable(trace, value):
    return value if type(value) is int and events.action(trace, value).strip() else None


def _main(record):
    if record.engine in ("agentdebugx", "chief"):
        return record.original_report
    return record.original_report.get("official_output") or {}


def local_steps(trace, record):
    """One engine only. A failed primary run has no vote. Preserve valid zero."""
    native = _usable(trace, record.native.get("step")) if record.original_report else None
    previous = _usable(trace, record.previous.get("step")) if record.report else None
    aux = None
    if record.engine == "agentdebugx":
        aux = step_selection.agentdebugx(trace, {"official_output": _main(record)}).step
    elif record.engine == "trajdebug":
        data = _main(record)
        aux = (data.get("critical_error") or {}).get("agent_critical_step")
        if (not record.original_report and not record.report
                and record.recovery.first and record.recovery.first.paired):
            aux = record.recovery.first.step
    elif record.engine != "chief":
        raise ValueError("Unknown engine")
    return native, previous, _usable(trace, aux)


def _counts(trace, step, change):
    text = events.action(trace, step)
    # Only count the new side of a replacement. Whole-file rewrites may include unchanged lines.
    marker = re.search(r'(?i)"(?:new_str|new_string|replacement|new_content)"\s*:\s*"((?:\\.|[^"\\])*)"',
                       text.replace('\\"', '"'))
    return len(marker[1]) if marker else change.size


def signals(trace, record, shared, *, previous=True):
    """Features use provenance and causal relationships. No task IDs, domains, raw tokens or gold indices."""
    if trace.outcome != "failed":
        return {}
    base, incumbent, aux = local_steps(trace, record)
    if not previous:
        incumbent = None
    if base is None and incumbent is None and aux is None:
        return {}
    edits = {m.step: m for m in shared.changes if not m.failed}
    size = {s: _counts(trace, s, m) for s, m in edits.items()}
    peak = max(size.values(), default=0)
    major = [s for s in edits if 2 * size[s] >= peak]
    replies = dict(shared.anchors.replies) if not shared.changes else {}
    consumer = shared.anchors.consumer if replies else None
    checked = {f.step for f in shared.checks}
    strongest = {f.step for f in shared.checks if f.confidence == "high"}
    causal = shared.replay
    rival = causal.other.step if causal.other else None
    reviewed = {x.step for x in (causal.first, shared.revisions.first) if x and x.paired}
    review = shared.revisions.lead if shared.revisions.lead in edits else None
    lead = causal.lead
    # A local nomination is required for an engine to participate. Never absorb a different engine's step.
    pool = (base, incumbent, aux, lead, rival, review, consumer, *edits, *(f.step for f in shared.checks))
    out = {}
    for s in dict.fromkeys(pool):
        if _usable(trace, s) is None:
            continue
        proposal = s == lead or s == review
        structural = s in edits or s == consumer
        original = s == base or s == incumbent or s == aux
        x = dict(native=s == base, previous=s == incumbent, auxiliary=s == aux,
                 agreement=base == incumbent == s, checked=s in checked, strong=s in strongest,
                 replay=s == lead, alternative=s == rival, paired=s in reviewed,
                 corroborated=original and (s in checked or proposal),
                 cross_check=proposal and s in checked,
                 edit=s in edits, sole_edit=s in edits and len(edits) == 1,
                 change_review=s == review, primary_change=s in major[:1],
                 size=log1p(size.get(s, 0)) / log1p(peak) if peak else 0,
                 reply=s in replies, consolidates=s == consumer,
                 located_action=structural and original)
        out[s] = {name: float(v) for name, v in x.items() if v}
    return out


def origin(record, rows):
    local = record.previous if record.engine == "trajdebug" and record.report else record.native
    preferred = local.get("step")
    return preferred if type(preferred) is int and preferred in rows else next(iter(rows), None)


def propose(record, rows, weights, *, margin=0):
    if not rows:
        return selection.Decision(None, "unavailable", ())
    anchor = origin(record, rows)
    order = ordered(rows, weights, anchor)
    winner = order[0]
    if score(weights, rows[winner]) - score(weights, rows[anchor]) < margin:
        winner = anchor
    pool = tuple(dict.fromkeys([winner, anchor, *order]))[:selection.MAX_CANDIDATES]
    return selection.Decision(winner, "retained" if winner == anchor else "ranked", pool)


def _guard(record, rows, weights, shared, *, confirm=False, protect=False):
    anchor = origin(record, rows)
    if anchor is None:
        return None, "unavailable"
    support = rows[anchor]
    rank = ordered(rows, weights, anchor)
    edits = [s for s in rank if rows[s].get("edit")]
    if edits:
        # Comparing submitted changes with subsequent debugging output requires a distinct action.
        if anchor in edits and (support.get("strong") or support.get("paired")
                                or protect and support.get("agreement")):
            return anchor, "edit_kept"
        return edits[0], "applied_change"
    if record.engine == "trajdebug" or support.get("replay") or support.get("agreement"):
        return anchor, "protected"
    consumer = shared.anchors.consumer
    if shared.anchors.replies and consumer in rows:
        if support.get("strong") and support.get("reply"):
            return anchor, "verified_reply"
        if protect and not rows[consumer].get("corroborated") and not rows[consumer].get("checked"):
            return anchor, "ambiguous"
        return consumer, "consolidation"
    if confirm:
        # Do not count two mentions in the common replay as two independent nominations.
        if not support.get("checked"):
            for s in rank:
                if s == anchor:
                    break
                x = rows[s]
                if (x.get("previous") or x.get("auxiliary")) and (
                    x.get("replay") or x.get("strong") or x.get("previous") and x.get("auxiliary")
                ):
                    return s, "corroborated"
        return anchor, "no_confirmation"
    decision = propose(record, rows, weights, margin=0.7)
    return decision.step, decision.route


@dataclass(frozen=True)
class Policy:
    view: str
    rule: str
    previous: bool = True
    margin: float = 0.0
    complete: bool = False
    receipts: bool = False
    require_quote: bool = False
    consensus_only: bool = False


VERSIONS = {
    28: Policy("base", "score"),
    29: Policy("raw", "score"),
    30: Policy("full", "score"),
    31: Policy("full", "score", previous=False),
    32: Policy("full", "score", margin=0.7),
    33: Policy("full", "guard"),
    34: Policy("full", "confirm"),
    35: Policy("base", "confirm"),
    36: Policy("raw", "confirm"),
    37: Policy("raw", "protect"),
    38: Policy("raw", "contract"),
    39: Policy("raw", "conservative"),
    40: Policy("base", "conservative"),
    41: Policy("raw", "sparse"),
    42: Policy("conditional", "strict"),
    43: Policy("conditional", "strict", margin=0.7),
    44: Policy("conditional", "strict", complete=True),
    45: Policy("conditional", "handoff", complete=True),
    46: Policy("decisive", "handoff", complete=True),
    47: Policy("base", "handoff", complete=True),
    48: Policy("decisive", "handoff", complete=True, receipts=True),
    49: Policy("decisive", "handoff", complete=True, receipts=True, require_quote=True),
    50: Policy("decisive", "handoff", complete=True, receipts=True, require_quote=True, consensus_only=True),
}


def select(record, shared, rows, weights, policy):
    if not rows:
        return selection.Decision(None, "unavailable", ())
    if policy.rule == "score":
        return propose(record, rows, weights, margin=policy.margin)
    anchor = origin(record, rows)
    winner, why = _guard(record, rows, weights, shared, confirm=policy.rule in ("confirm", "protect"),
                         protect=policy.rule == "protect")
    pool = tuple(dict.fromkeys((winner, anchor, *ordered(rows, weights, anchor))))[:selection.MAX_CANDIDATES]
    return selection.Decision(winner, why, pool)


def combine(decisions, mode, previous, shared):
    if mode not in ("standard", "deep"):
        raise ValueError("Expected standard or deep")
    keys = MODE_ENGINES["standard"] + (("trajdebug",) if mode == "deep" else ())
    steps = {k: decisions[k].step for k in keys if decisions[k].step is not None}
    pool = tuple(dict.fromkeys(steps.values()))
    if len(pool) <= 1:
        return selection.Decision(next(iter(pool), None), "single", pool)
    # A common replay is one observation regardless of how many engines reused it.
    edits = {m.step for m in shared.changes if not m.failed}
    applied = [s for s in pool if s in edits]
    if len(applied) == 1:
        return selection.Decision(applied[0], "edit", pool)
    if type(previous) is int and previous in pool:
        return selection.Decision(previous, "retained", pool)
    for proof in (shared.revisions.first, shared.replay.first):
        if proof and proof.paired and proof.confidence == "high" and proof.step in pool:
            return selection.Decision(proof.step, "paired", pool)
    step = next(steps[k] for k in ("trajdebug", "chief", "agentdebugx") if k in steps)
    return selection.Decision(step, "local", pool)


_ACK = re.compile(r"(?i)(?:exit code\s*(?:[:=]\s*)?0\b|successfully|(?:has been|file|was) (?:edited|"
                  r"created|updated|written|modified|changed|patched)|applied (?:success|patch)|"
                  r"修改成功|写入成功|已(?:更新|编辑|修改))")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,}|[\u3400-\u9fff]{2,6}")


def _overlap(text, context):
    terms = {w.lower() for w in _WORD.findall(text)}
    return len(terms.intersection(w.lower() for w in _WORD.findall(context))) / max(1, len(terms))


def compressed_changes(trace, summaries, changes):
    """An optional TrajDebug restoration path. Never trust a summary without the submitted operation.

    Both the before/after pair and a successful receipt must exist for an eligible operation.
    No feature depends on the final adjudication, another engine, or the availability of a label.
    """
    if trace.outcome != "failed" or not isinstance(summaries, dict):
        return {}
    if set(summaries) != {str(i) for i in range(len(trace.messages))}:
        return {}
    candidates = {}
    for edit in changes:
        i = edit.step
        if edit.failed or not events.action(trace, i) or i + 1 >= len(trace.messages):
            continue
        cur, later = summaries[str(i)], summaries[str(i+1)]
        if not isinstance(cur, dict) or not isinstance(later, dict):
            continue
        a, b, c = cur.get("th1"), cur.get("th3"), later.get("th1")
        if not all(isinstance(t, str) and t.strip() for t in (a, b, c)):
            continue
        obs = interventions._return(trace, i)
        if not obs or not _ACK.search(obs) or not _ACK.search(c):
            continue
        own = events.action(trace, i)
        if not _overlap(a, own):
            continue
        candidates[i] = dict(goal=_overlap(trace.task_description, a),
                             intent=_overlap(trace.task_description, b),
                             changed=log1p(len(own)), rewrite=float(edit.replaces))
    if candidates:
        first, last = min(candidates), max(candidates)
        peak = max(item["changed"] for item in candidates.values())
        for s, features in candidates.items():
            features["changed"] = features["changed"] / peak
            features["introduction"] = float(s == first)
            features["revision"] = float(s == last)
    return candidates


def _submitted(trace, shared):
    """Only an acknowledged write can supersede a decision on the basis of task coverage."""
    return {m.step: _overlap(trace.task_description, events.action(trace, m.step))
            for m in shared.changes if not m.failed and _ACK.search(interventions._return(trace, m.step))}


def verified_change(trace, record, shared, rows, weights, choice, summaries=None):
    coverage = _submitted(trace, shared)
    if not coverage:
        return choice
    if not rows:
        if record.engine != "trajdebug" or record.original_report or record.report:
            return choice
        candidates = compressed_changes(trace, summaries, shared.changes)
        # Independent agreement of the original action and its local, compressed intention.
        common = [s for s in candidates if s in coverage and coverage[s] and candidates[s]["goal"]]
        if not common:
            return choice
        best = max(common, key=lambda s: (coverage[s], candidates[s]["goal"]))
        if any(candidates[s]["goal"] > candidates[best]["goal"] for s in common):
            return choice
        pool = tuple(dict.fromkeys([best, *common]))[:selection.MAX_CANDIDATES]
        return selection.Decision(best, "partial_compression", pool)
    peak = max(coverage.values())
    if not peak:
        return choice
    rank = ordered(rows, weights, origin(record, rows))
    tied = [s for s in rank if coverage.get(s) == peak]
    if not tied:
        return choice
    # Prefer an incumbent with the same relevance, otherwise use the ranker on ties.
    best = choice.step if choice.step in tied else tied[0]
    if best == choice.step:
        return choice
    pool = tuple(dict.fromkeys((best, *choice.candidates)))[:selection.MAX_CANDIDATES]
    return selection.Decision(best, "contract", pool)


def _conservative(record, rows, weights, shared, *, sparse):
    s = origin(record, rows)
    if s is None:
        return None, "unavailable"
    base = rows[s]
    if shared.changes:
        return _guard(record, rows, weights, shared, confirm=True, protect=True)
    if record.engine == "trajdebug" or base.get("agreement") or base.get("auxiliary"):
        return s, "local_consensus"
    prev = record.previous.get("step")
    prior = rows.get(prev, {})
    if prior.get("previous") and prior.get("strong") and prior.get("reply") and not base.get("strong"):
        return prev, "verified_offer"
    if sparse and not shared.anchors.replies and not shared.checks:
        return s, "no_witness"
    return _guard(record, rows, weights, shared, confirm=True)


def decide(trace, record, shared, rows, weights, policy, *, summaries=None):
    if trace.outcome != "failed":
        return selection.Decision(None, "unavailable", ())
    if not policy.previous:
        record = replace(record, previous={})
    if policy.receipts and shared.changes:
        checked = confirmed(trace, shared)
        if not checked.changes:
            anchor = origin(record, rows)
            return selection.Decision(anchor, "unconfirmed", () if anchor is None else (anchor,))
        shared = checked
        verified = {edit.step for edit in shared.changes}
        # Keep every local nomination, but don't rank a rejected write as an applied edit.
        rows = {s: (row if s in verified else {k: x for k, x in row.items()
                                               if k not in ("edit", "sole_edit", "primary_change", "size",
                                                            "change_review", "located_action")})
                for s, row in rows.items()}
    if policy.rule in ("conservative", "sparse", "strict", "handoff") and rows:
        if policy.rule == "handoff":
            s, rationale = _handoff(record, rows, weights, shared)
        elif policy.rule == "strict":
            s, rationale = _strict(record, rows, weights, shared)
        else:
            s, rationale = _conservative(record, rows, weights, shared, sparse=policy.rule == "sparse")
        anchor = origin(record, rows)
        if policy.margin and s != anchor and not shared.changes and not rows[s].get("checked"):
            if score(weights, rows[s]) - score(weights, rows[anchor]) < policy.margin:
                s, rationale = anchor, "unsafe"
        pool = tuple(dict.fromkeys((s, anchor, *ordered(rows, weights, anchor))))[:selection.MAX_CANDIDATES]
        choice = selection.Decision(s, rationale, pool)
    else:
        choice = select(record, shared, rows, weights, policy)
    if policy.rule in ("contract", "conservative", "sparse", "strict", "handoff"):
        return verified_change(trace, record, shared, rows, weights, choice, summaries)
    return choice


def needs_reading(trace, record, shared):
    """Request an extra view only where an actual disagreement can change the selected step."""
    if (trace.outcome != "failed" or record.engine == "trajdebug"
            or shared.changes or not record.original_report):
        return False
    native, previous, aux = local_steps(trace, record)
    return native is not None and native != previous and native != aux and (
        previous is not None or aux is not None or shared.anchors.consumer is not None
    )


def _strict(record, rows, weights, shared):
    anchor = origin(record, rows)
    if anchor is not None and not shared.changes and rows[anchor].get("replay"):
        return anchor, "independent_confirmation"
    return _conservative(record, rows, weights, shared, sparse=False)


def _handoff(record, rows, weights, shared):
    """When a decision is relayed to an executor, prefer direct evidence on the offer."""
    prev = record.previous.get("step")
    local = rows.get(prev, {})
    base = rows[origin(record, rows)]
    if (local.get("previous") and local.get("reply") and local.get("strong")
            and not base.get("reply") and not base.get("strong")):
        return prev, "supported_reply"
    return _strict(record, rows, weights, shared)


def active_view(trace, record, shared, view):
    if view not in ("conditional", "decisive"):
        return view
    if not needs_reading(trace, record, shared):
        return "base"
    if view == "decisive":
        head, previous, _ = local_steps(trace, record)
        if any(f.step == head for f in shared.checks) and shared.anchors.consumer is None:
            return "base"
        if previous is not None and previous in dict(shared.anchors.replies) and any(
            f.step == previous and f.confidence == "high" for f in shared.checks
        ) and head not in dict(shared.anchors.replies):
            return "base"
    return "raw"


def _existing(trace, step, prior):
    result = explanation.from_claim(trace, step, prior)
    support, basis = prior.get("support"), prior.get("basis")
    if (result.quotes and isinstance(support, str) and support.strip() and support not in result.quotes
            and type(basis) is int and 0 <= basis < len(trace.messages) and basis != step
            and support in trace.messages[basis].content):
        result = replace(result, basis=basis, support=support)
    return result


def reason(trace, step, record, shared, policy, *, reviews=None, extra=None):
    """Use explanations only from this path, and only for its fixed action."""
    from . import intervention_policy as prior_policy

    if step is None or _usable(trace, step) is None:
        return explanation.Reason(step)
    options = []
    claims = [record.native] if record.original_report else []
    if record.engine == "agentdebugx":
        claims.extend(prior_policy._aligned(trace, step, record.engine, {"official_output": record.original_report}))
    if policy.previous:
        if record.report:
            options.append(_existing(trace, step, record.previous))
        claims.extend(prior_policy._aligned(trace, step, record.engine, record.report))
        attr = record.report.get("attribution") or {}
        claims.append(dict(step=attr.get("critical_step"), cause=attr.get("summary"), source="aligned_report"))
    options.append(explanation.explain(trace, step, originals=claims, findings=shared.checks,
                                       reviews=reviews if policy.previous and record.engine == "trajdebug" else None))
    for check in (shared.replay, shared.revisions, record.recovery):
        for item in (check.first, check.other):
            if item and item.step == step and item.confidence != "low":
                options.append(_existing(trace, step, dict(step=step, cause=item.cause, quotes=[item.quote],
                                                          basis=item.basis, support=item.support, source="causal")))
    best = max((r for r in options if r.cause), key=explanation.rank, default=explanation.Reason(step))
    if not extra or not needs_explanation(best, policy, record):
        return best
    extended = explanation.explain(trace, step, findings=events.findings(trace, extra, focus=(step,)))
    if not extended.cause:
        extended = prior_policy.cited(trace, step, extra)
    if not extended.cause or (best.cause and not extended.paired):
        return best
    return extended


def needs_explanation(current, policy, record):
    if not policy.complete or current.step is None:
        return False
    if not current.cause:
        return True
    if not policy.require_quote or current.quotes:
        return False
    if not policy.consensus_only:
        return True
    return bool(record.original_report and record.report
                and record.native.get("step") == current.step == record.previous.get("step"))


def project(trace, mode, step, members, prior):
    """Re-use only same-mode text or a member's exact-step text."""
    options = [_existing(trace, step, prior)]
    options.extend(members[k] for k in MODE_ENGINES[mode] if members[k].step == step)
    return max((r for r in options if r.cause), key=explanation.rank, default=explanation.Reason(step))


_REJECT = re.compile(r"(?i)\b(?:not (?:successfully|applied|edited|modified|updated)|unsuccessfully|"
                     r"exit code\s*[:=]?\s*[1-9]|permission denied|failed to (?:edit|apply|update|write))"
                     r"|(?:修改|更新|写入)失败|未成功")


def confirmed(trace, shared):
    """Look for a success receipt in the return, not in text from an earlier speaker."""
    def applied(m):
        if m.failed:
            return False
        result = interventions._return(trace, m.step)
        if result.lstrip().startswith("[observed ") and "[observed tool]" not in result:
            return False
        receipt = result.rsplit("[observed tool]", 1)[-1]
        return bool(_ACK.search(receipt) and not _REJECT.search(receipt))

    return replace(shared, changes=tuple(m for m in shared.changes if applied(m)))


def needs_recovery(trace, record, shared, summaries, policy):
    if (trace.outcome != "failed" or record.engine != "trajdebug"
            or record.original_report or record.report):
        return False
    if policy.receipts:
        empty = selection.Decision(None, "unavailable", ())
        local = verified_change(trace, record, confirmed(trace, shared), {}, {}, empty, summaries)
        if local.step is not None:
            return False
    return bool(summaries)


async def evaluate(trace, settings, records, prior_modes, shared, weights, complete, *,
                   version, summaries=None, reviews=None):
    """Replay a version with aligned native/R14 reports and verified first-stage compressions.

    The caller verifies model, input and artifact hashes. The inference path accepts no grading
    material. Candidate evidence and supplemental text remain in separate calls.
    """
    policy = VERSIONS[version]
    if trace.outcome != "failed":
        return {}
    required = MODE_ENGINES["deep"]
    if any(records[e].engine != e for e in required):
        raise ValueError("Inconsistent engine records")
    # Drop pre-filled optional views so a previous replay cannot affect a cheaper treatment.
    base = replace(shared, replay=Review(), revisions=Review())
    local = {e: replace(records[e], recovery=Review()) for e in required}

    async def read(stage, packet):
        if packet is None:
            return Review()
        answer = await complete(stage, packet.body)
        return Review(*replay.read(trace, packet, answer), replay.nomination(trace, packet, answer))

    td = local["trajdebug"]
    if needs_recovery(trace, td, base, summaries, policy):
        review = await read("recovery", replay.from_compressions(trace, settings, summaries))
        local["trajdebug"] = replace(td, recovery=review)
    views = {e: active_view(trace, item, base, policy.view) for e, item in local.items()}
    expanded = base
    if any(v in ("raw", "full") for v in views.values()):
        expanded = replace(base, replay=await read("causal", replay.packet(trace, settings)))
    if policy.view == "full":
        packet = replay.revisions(trace, settings, base.changes)
        expanded = replace(expanded, revisions=await read("edits", packet))

    plan = step_selection.plan(trace, _main(td))
    enabled = {k: v for k, v in (reviews or {}).items() if plan and k in plan.views()}
    picks, reasons, supplements = {}, {}, {}
    for engine, item in local.items():
        evidence = expanded if views[engine] in ("raw", "full") else base
        features = signals(trace, item, evidence, previous=policy.previous)
        pick = decide(trace, item, evidence, features, weights[engine], policy,
                      summaries=summaries if engine == "trajdebug" else None)
        picks[engine] = pick
        text = reason(trace, pick.step, item, evidence, policy, reviews=enabled)
        if needs_explanation(text, policy, item):
            if pick.step not in supplements:
                body = interventions.explanation_request(trace, settings, pick.step)
                supplements[pick.step] = await complete("explain", body) if body else None
            text = reason(trace, pick.step, item, evidence, policy,
                          reviews=enabled, extra=supplements[pick.step])
        reasons[engine] = text
    # A conditional review requested by a non-member must never enter a combination.
    common = expanded if policy.view in ("raw", "full") else base
    if policy.receipts:
        common = confirmed(trace, common)
    for mode in ("standard", "deep"):
        prior = prior_modes.get(mode, {}) if policy.previous else {}
        picks[mode] = combine(picks, mode, prior.get("step"), common)
        reasons[mode] = project(trace, mode, picks[mode].step, reasons, prior)
    return {e: dict(**asdict(reasons[e]), route=p.route, candidates=p.candidates) for e, p in picks.items()}
