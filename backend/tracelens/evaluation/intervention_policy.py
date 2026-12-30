"""Versioned offline experiment. Re-rank single-engine results, then resolve only within each mode."""

from dataclasses import asdict, replace

from tracelens.diagnosis import upstream
from tracelens.diagnosis.modes import MODE_ENGINES

from . import event_explanation as ee, event_review as events, event_selection as selection
from . import intervention_rank as rank, interventions, step_selection


def reading(trace, settings, version):
    if version == 17 or version == 19 and rank.worth_reading(trace):
        return interventions.request(trace, settings)
    if version >= 22 and any(rank._NAV.match(events.action(trace, m.step).strip()) for m in trace.messages):
        return interventions.request(trace, settings)
    return None


def choose(trace, engine, report, prior, common, weights, version):
    if not 15 <= version <= 27:
        raise ValueError("Unsupported experimental version")
    rows = rank.features(trace, engine, report, prior, common)
    if not rows:
        return selection.Decision(None, "unavailable", ())
    head = prior["step"]
    if head not in rows:
        head = None
    order = rank.ordered(rows, weights, head)
    if version == 15:
        step, reason = rank.transfer(trace, engine, prior, common.anchors, common.changes), "transfer"
        order = list(prior["candidates"])
    elif version <= 17:
        step, reason = order[0], "ranked"
    else:
        router = (rank.route if version <= 19 else rank.lineage if version == 20
                  else rank.selective if version <= 22 else rank.path)
        step, reason = router(trace, engine, common, rows, head, order)
    if version >= 25 and not common.changes:
        boundary = interventions.stalled(trace)
        if boundary in rows:
            step, reason = boundary, "stalled"
    pool = tuple(dict.fromkeys(s for s in (step, head, *order) if s in rows))[:selection.MAX_CANDIDATES]
    return selection.Decision(step if step in pool else None, reason, pool)


def combine(picks, prior, mode, version):
    members = MODE_ENGINES[mode]
    choices = {k: picks[k].step for k in members if picks[k].step is not None}
    votes = tuple(choices.values())
    pool = tuple(dict.fromkeys(votes))
    if len(pool) <= 1:
        return selection.Decision(next(iter(pool), None), "only_choice", pool)
    # Aggregation of the very same shared evidence is not a second independent verification.
    strong = ("fresh_failure", "material_change", "reviewed_navigation", "offer_before_commit",
              "explicit_conclusion", "delegated_script")
    if version >= 27:
        # Never eject an in-scope incumbent solely on the strength of a later reading or conclusion.
        strong = ("fresh_failure", "first_data_error", "material_change", "offer_before_commit",
                  "delegated_script", "stalled")
    anchors = {s for k, s in choices.items() if picks[k].route in strong}
    if len(anchors) == 1:
        return selection.Decision(next(iter(anchors)), "action", pool)
    if prior["step"] in pool:
        return selection.Decision(prior["step"], "retained", pool)
    for k in ("trajdebug", "chief", "agentdebugx"):
        if k in choices:
            return selection.Decision(choices[k], "fallback", pool)


def _aligned(trace, step, engine, report):
    if engine == "chief":
        issue = upstream._issues(trace, report).get(step)
        if issue and issue["data_issue"]["source_step"] in (step, None):
            yield dict(step=step, cause=issue["data_issue"]["explanation"], source="issue")
    if engine == "agentdebugx":
        attribution = (report.get("official_output") or {}).get("attribution") or {}
        for h in [attribution.get("primary") or {}, *attribution.get("hypotheses", [])]:
            if (type(h.get("step_index")) is int and h["step_index"] == step
                    and h.get("span_id") in (None, f"step-{step}")):
                yield dict(step=step, cause=h.get("rationale"), quotes=h.get("evidence"), source="hypothesis")


def reason(trace, engine, report, prior, step, common, *, reviews=None, extra=()):
    if step is None:
        return ee.Reason(None)
    options = []
    if prior["step"] == step:
        options.append(ee.Reason(step, prior["cause"], prior["source"], tuple(prior["quotes"]),
                                 prior["basis"], prior["support"]))
    options.append(ee.explain(trace, step, originals=_aligned(trace, step, engine, report),
                              findings=common.checks + common.paired + tuple(extra),
                              reviews=reviews if engine == "trajdebug" else None))
    return max(options, key=ee.rank)


def project(trace, prior, picks, reasons):
    result = {}
    for k, decision in picks.items():
        step = decision.step
        if k in ("standard", "deep"):
            options = [ee.from_claim(trace, step, prior[k])]
            options.extend(reasons[e] for e in MODE_ENGINES[k] if reasons[e].step == step)
            explanation = max(options, key=ee.rank)
        else:
            explanation = reasons[k]
        assert step == explanation.step
        result[k] = dict(**asdict(explanation), route=decision.route, candidates=decision.candidates)
    return result


def cited(trace, step, answer):
    """An explicit absence of a second event is different from a fabricated second citation."""
    missing = ee.Reason(step)
    if step is None or events.leads(trace, answer) != (step,):
        return missing
    findings = answer["output"]["findings"]
    if len(findings) != 1:
        return missing
    f = findings[0]
    if (f.get("basis", -1) is not None or f.get("support") != "" or f.get("confidence") not in ("medium", "high")
            or f.get("kind") not in ("decision", "omission", "execution", "repetition")):
        return missing
    fault, impact = f.get("fault"), f.get("impact")
    if (not isinstance(fault, str) or not isinstance(impact, str)
            or not fault.strip() or not impact.strip() or fault.strip() == impact.strip()):
        return missing
    return ee.Reason(step, fault.strip() + " " + impact.strip(), "action_only", (f["quote"],))


async def evaluate(trace, settings, reports, prior, common, weights, complete, *, reviews=None, version=27):
    """Apply to an R14 replay. The caller provides matching reports, projected claims and raw checks.

    complete(stage, body) is the same parsed-response interface as root_review. No labels are read.
    Inference accepts only pre-fitted weights. Each engine gets its own explanation request.
    """
    if trace.outcome != "failed" or not any(reports.get(e) for e in MODE_ENGINES["deep"]):
        return {}
    memo = {}

    async def request(stage, body):
        if not body:
            return None
        key = stage, body["messages"][-1]["content"]
        if key not in memo:
            memo[key] = await complete(stage, body)
        return memo[key]

    answer = await request("intervention", reading(trace, settings, version))
    common = replace(common, audit=events.leads(trace, answer), paired=events.findings(trace, answer))
    picks, reasons = {}, {}
    for engine in MODE_ENGINES["deep"]:
        report = reports.get(engine, {})
        local = prior[engine]
        pick = choose(trace, engine, report, local, common, weights.get(engine, {}), version)
        step = pick.step
        picks[engine] = pick
        planned = {}
        if engine == "trajdebug" and reviews:
            plan = step_selection.plan(trace, report.get("official_output") or {})
            if plan:
                planned = {name: reviews[name] for name in plan.views() if name in reviews}
        result = reason(trace, engine, report, local, step, common, reviews=planned)
        if version >= 24 and step is not None and not result.cause:
            if version < 26:
                answer = await request("verify", events.request(trace, settings, focus=(step,)))
            else:
                answer = await request("explain", interventions.explanation_request(trace, settings, step))
            extra = events.findings(trace, answer, focus=(step,))
            result = reason(trace, engine, report, local, step, common, reviews=planned, extra=extra)
            if not result.cause and version >= 26:
                result = cited(trace, step, answer)
        reasons[engine] = result
    for mode in ("standard", "deep"):
        picks[mode] = combine(picks, prior[mode], mode, version)
    return project(trace, prior, picks, reasons)
