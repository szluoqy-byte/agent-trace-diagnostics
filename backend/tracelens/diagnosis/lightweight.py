"""Versioned workbench synthesis for standard and deep failure diagnoses."""

from dataclasses import asdict

from . import explanation, guarded, upstream
from .arbitration import complete_once
from .modes import MODE_ENGINES


STRATEGY = "lightweight_v1"
MODEL_FAILURES = {"empty", "length", "filtered", "http", "connection", "format"}


def unresolved(status="insufficient"):
    """Never let the legacy projector substitute a different engine on read."""
    return dict(strategy=STRATEGY, status=status, preferred_engine=None, critical_step=None,
                summary="本次综合未定位到有效的关键步骤。", evidence=[])


def needs_explanation(report):
    """A pending message must never become a confirmed diagnosis or an input to grouping."""
    saved = report.get("synthesis") or {}
    if not saved:
        return (report.get("root_selection") or {}).get("explanation_status") == "step_only"
    return saved.get("strategy") == STRATEGY and not (saved.get("diagnosis") or {}).get("root_cause")


def project(saved, *, step_count):
    """Selection used execution-time evidence absent from list views. Validate, never re-rank."""
    step = saved.get("critical_step")
    if type(step) is not int or step < 0 or (step_count is not None and step >= step_count):
        if step is None and saved.get("status") in {"insufficient", "failed", "incomplete"}:
            return saved
        return unresolved()
    return saved


async def synthesize(trace, reports, settings, *, mode):
    """Selection is local. Only a missing, supportable explanation can request a completion."""
    if trace.outcome != "failed":
        return {"status": "not_needed"}
    scoped = {name: reports[name] for name in MODE_ENGINES[mode] if name in reports}
    decision = upstream.shortlist(trace, scoped, mode=mode)
    step = decision.pick.step
    if step is None:
        return unresolved("incomplete" if len(scoped) < 2 else "insufficient")

    base, pending = guarded.prepare_fixed(trace, scoped, settings, decision.pick)
    if pending:
        body, refs = pending
        answer = await complete_once(settings, body, lambda text: explanation.checked(text, step, refs))
        base.update(answer)

    # A selected non-head step has no matching engine category. Do not borrow the primary's.
    source = base.get("source")
    preferred = source or next((name for name, report in scoped.items()
                                if (report.get("attribution") or {}).get("critical_step") == step), None)
    state = base["status"]
    result = dict(
        strategy=STRATEGY, status="completed", critical_step=step, preferred_engine=preferred,
        route=decision.pick.route, explanation_status=state,
        summary=base.get("cause") or "已定位关键步骤，现有证据不足以确认根因。",
        evidence=base.get("evidence", []), model=settings.model, calls=base["calls"], requests=base["requests"],
    )
    if not base["calls"]:
        result.update(prompt_tokens=0, completion_tokens=0)
    for key in ("prompt_tokens", "completion_tokens", "http_status", "attachment"):
        if key in base:
            result[key] = base[key]
    if decision.pick.single_engine:
        result["single_engine"] = decision.pick.single_engine
    if decision.alternatives:
        result["auxiliary_candidates"] = [asdict(item) for item in decision.alternatives]
    if source:
        result["explanation_source"] = source
    if state in MODEL_FAILURES:
        result.update(status="failed", failure=state, summary="已定位关键步骤，根因解释请求未完成。")
    if base.get("cause"):
        result["diagnosis"] = {"root_cause": base["cause"]}
    return result
