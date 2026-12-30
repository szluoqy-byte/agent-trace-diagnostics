"""Bounded review requests, cache accounting and publication of the R107 decision."""

import asyncio
import hashlib
import json
from dataclasses import asdict
from time import monotonic

from tracelens.evaluation import event_explanation, event_review, step_review
from tracelens.observability import log_event, log_exception, log_scope
from tracelens.storage.engine_cache import cache_directory, read_engine_report, write_engine_report

from . import arbitration, caching, lightweight, root_baseline, upstream
from .evidence import evidence_field, locate_quote, root_evidence, summarize_evidence
from .modes import MODE_ENGINES
from .root_input import action_reference, requires_action_quote, review_trace


_FIELDS = ("requests", "prompt_tokens", "completion_tokens")
_UNBOUND = "已定位关键步骤，现有证据不足以确认根因。"


class _StopReview(Exception):
    """A failed optional request should not trigger further review requests."""


def _localized(settings, stage, body):
    if settings.prompt_language != "en" or stage in {"chain", "neutral"}:
        return body
    system, *messages = body["messages"]
    prompt = system["content"].replace("Chinese", "English").replace("用中文", "用英文")
    prompt += "\nWrite fault and impact in English. Keep all evidence verbatim."
    return {**body, "messages": [{**system, "content": prompt}, *messages]}


def _valid(stage, data):
    if not isinstance(data, dict):
        return False
    if stage in {"chain", "neutral"}:
        return "step" in data and (data["step"] is None or type(data["step"]) is int)
    if stage == "causal":
        return "primary" in data and (data["primary"] is None or isinstance(data["primary"], dict))
    items = data.get("links" if stage == "timeline" else "findings")
    return isinstance(items, list) and all(isinstance(item, dict) for item in items)


class Requests:
    """One response per distinct input, including when several engines need the same explanation."""

    def __init__(self, trace, settings, reports, fresh):
        self.settings = settings
        self.fresh = fresh
        self.owner = "agentdebugx" if "agentdebugx" in reports else next(iter(reports))
        config = {field: getattr(settings, field) for field in (*caching.MODEL_FIELDS, "stream")}
        self.scope = [root_baseline.VERSION, caching.evidence_digest(trace), config]
        self.answers = {}
        self.failures = []
        self.usage = dict.fromkeys((*_FIELDS, "calls", "cache_hits"), 0)

    async def __call__(self, stage, body):
        body = _localized(self.settings, stage, body)
        owner = "trajdebug" if stage in {"chain", "neutral"} else self.owner
        key = json.dumps([self.scope, stage, body], ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(key.encode()).hexdigest()
        if digest in self.answers:
            return self.answers[digest]

        path = cache_directory(self.settings.data_dir, owner) / "root-review" / (digest + ".json")
        cached = None if self.fresh else await asyncio.to_thread(read_engine_report, path)
        if cached and cached.get("key") == digest and _valid(stage, cached.get("output")):
            answer = {"status": "done", "output": cached["output"]}
            self.usage["cache_hits"] += 1
        else:
            with log_scope(engine=owner, stage="root_" + stage):
                answer = await arbitration.complete_once(self.settings, body, step_review.parse)
            for field in (*_FIELDS, "calls"):
                self.usage[field] += answer.get(field) or 0
            if answer.get("status") == "done" and _valid(stage, answer.get("output")):
                try:
                    await asyncio.to_thread(write_engine_report, path, {"key": digest, "output": answer["output"]})
                except (OSError, TypeError, ValueError) as exc:
                    log_exception("root_review.cache_failed", exc, level="WARNING", stage=stage)
            else:
                status = answer.get("status")
                error = status if status in lightweight.MODEL_FAILURES else "format"
                self.failures.append({"stage": stage, "error": error})
                log_event("root_review.rejected", level="WARNING", stage=stage, error_code=error)
                raise _StopReview
        self.answers[digest] = answer
        return answer


def _refs(trace, reason):
    refs = []
    for step, quote, role in ((reason.step, next(iter(reason.quotes), ""), "candidate"),
                              (reason.basis, reason.support, "support")):
        if type(step) is not int or not quote:
            continue
        ref = locate_quote(quote, trace, preferred=step, exact_step=True)
        if ref["original_matched"]:
            if role == "candidate":
                # The same text can occur in an observation before it is repeated by the actor.
                message = trace.messages[step]
                observed, _ = event_review.parts(message)
                start = message.content.find(quote, len(observed))
                if start == -1:
                    continue
                end = start + len(quote)
                ref = {k: v for k, v in ref.items() if not k.startswith("field_")}
                ref.update(start=start, end=end, **evidence_field(message, start, end))
            refs.append({**ref, "role": role})
    return refs


def _bound_reason(trace, reason):
    """A copied input or a neighboring quote alone cannot support an execution diagnosis."""
    refs = _refs(trace, reason)
    if (reason.step is not None and requires_action_quote(trace.messages[reason.step])
            and not any(r["role"] == "candidate" for r in refs)):
        return event_explanation.Reason(reason.step), []
    return reason, refs


def _project(trace, report, decision, reason):
    step = decision.step
    old = report["attribution"]
    changed = step != old.get("critical_step")
    reason, refs = _bound_reason(trace, reason)
    selection = dict(version=root_baseline.VERSION, route=decision.route, candidates=list(decision.candidates),
                     original_step=old.get("critical_step"), original_cited=bool(root_evidence(report)),
                     changed=changed, source=reason.source)
    scoped = step is not None and requires_action_quote(trace.messages[step])
    if step is None or (not reason.cause and (changed or scoped or not old.get("summary"))):
        selection["explanation_status"] = "step_only"
    result = {**report, "root_selection": selection}
    if not changed and not reason.cause and not scoped:
        return result
    summary = reason.cause or (_UNBOUND if step is not None else "本次诊断未定位到有效的关键步骤。")
    if changed:
        # Expose the original engine output unchanged, but never carry annotations to a new owner.
        result["attribution"] = dict(critical_step=step, summary=summary, reasoning=summary,
                                     category="", critical_instance_id=None, confidence="unrated",
                                     source=root_baseline.VERSION, fix_suggestions=[])
        result["root_cause_agent"] = trace.messages[step].name if step is not None else None
        result["evidence"] = refs
        result["warnings"] = ["原引擎提示：" + text for text in report.get("warnings") or []]
        if not refs:
            result["warnings"].append("调整后的关键步骤缺少可核验的原文，请结合轨迹复核。")
    else:
        result["attribution"] = {**old, "summary": summary, "reasoning": summary}
        evidence = list(report.get("evidence") or [])
        if scoped:
            # Rebind at the action's offset even if the same quote occurred in the request.
            evidence = [r for r in evidence if r.get("step") != step or action_reference(trace.messages[step], r)]
        seen = {(r.get("step"), r.get("quote")) for r in evidence}
        result["evidence"] = evidence + [r for r in refs if (r["step"], r["quote"]) not in seen]
    result["evidence_summary"] = summarize_evidence(report.get("triggers") or [], report.get("instances") or [],
                                                    result["evidence"])
    return result


def _synthesis(trace, settings, mode, result, reports):
    pick = result.combined
    if pick.step is None:
        return lightweight.unresolved(trace=trace)
    names = [e for e in MODE_ENGINES[mode] if result.decisions[e].step == pick.step]
    source = max(names, key=lambda name: (bool(result.reasons[name].cause), event_explanation.rank(result.reasons[name])))
    reason, bound = _bound_reason(trace, result.reasons[source])
    refs = [{**ref, "engine": source} for ref in bound]
    saved = dict(strategy=lightweight.STRATEGY, status="completed", critical_step=pick.step, route=pick.route,
                 preferred_engine=source, summary=reason.cause or _UNBOUND, evidence=refs, model=settings.model,
                 explanation_status="reused" if reason.cause else "step_only")
    if reason.cause:
        saved.update(explanation_source=source, diagnosis={"root_cause": reason.cause})
    heads = [result.decisions[e].step for e in MODE_ENGINES[mode] if result.decisions[e].step is not None]
    if len(heads) == 1:
        saved["single_engine"] = source
    elif mode == "standard":
        extra = upstream.alternatives(trace, reports, heads, pick.step)
        if extra:
            saved["auxiliary_candidates"] = [asdict(item) for item in extra]
    return saved


async def refine(trace, settings, reports, *, mode, fresh_cache=False):
    """Return new member views and an optional fixed synthesis. Preserve original reports on failure."""
    if (trace.outcome != "failed" or mode in {"dual", "dual_chief"} or not settings or not settings.ready
            or set(reports) != set(MODE_ENGINES[mode])
            or not all(r.get("official_output") and r.get("attribution") for r in reports.values())):
        return reports, None
    started = monotonic()
    requests = Requests(trace, settings, reports, fresh_cache)
    summary = None
    try:
        trace = review_trace(trace)
        result = await root_baseline.select(trace, settings, reports, mode, requests)
        projected = {e: _project(trace, r, result.decisions[e], result.reasons[e]) for e, r in reports.items()}
        if result.combined:
            summary = _synthesis(trace, settings, mode, result, projected)
        reports = projected
    except _StopReview:
        pass
    except Exception as exc:
        log_exception("root_review.failed", exc, level="WARNING")
        requests.failures.append({"stage": "projection", "error": "failed"})
    duration = round(monotonic() - started, 2)
    audit = dict(version=root_baseline.VERSION, status="fallback" if requests.failures else "completed",
                 seconds=duration, failures=requests.failures, usage=requests.usage)
    log_event("root_review.finished", duration_ms=round(duration * 1000), outcome=audit["status"],
              request_count=requests.usage["requests"], strategy=root_baseline.VERSION)
    primary = next(iter(reports))
    report = {**reports[primary], "root_review": audit}
    if summary is not None:
        summary.update(selection_policy=root_baseline.VERSION, **requests.usage)
    else:
        usage = dict(report.get("usage") or {})
        for field in (*_FIELDS, "cache_hits"):
            usage[field] = (usage.get(field) or 0) + requests.usage[field]
        report.update(usage=usage, duration_seconds=(report.get("duration_seconds") or 0) + duration)
    return {**reports, primary: report}, summary
