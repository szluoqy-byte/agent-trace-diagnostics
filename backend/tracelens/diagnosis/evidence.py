"""Locate unchanged upstream quotes in original inputs or official views.

This is display metadata, never a filter on upstream triggers or attribution.
"""


def step_references(report):
    """Yield the evidence channels used to substantiate an engine's selected step."""
    yield from report.get("evidence") or []
    for trigger in report.get("triggers") or []:
        if trigger.get("commitment"):
            yield trigger["commitment"]
    for row in report.get("instances") or []:
        yield from row.get("lifecycle_evidence") or []


def root_evidence(report):
    root = (report.get("attribution") or {}).get("critical_step")
    return [ref for ref in step_references(report)
            if root is not None and ref.get("step") == root and ref.get("original_matched")]


def evidence_field(message, start, end):
    for field in message.evidence_fields:
        if field["start"] <= start and end <= field["end"]:
            offset = field["source_start"] + start - field["start"]
            return {"field_path": field["field"], "field_start": offset, "field_end": offset + end - start,
                    "field_view": "normalized"}
    return {}


def locate_quote(quote, trace, *, preferred=None, through=None, exact_step=False, pool=None, focus=None):
    if isinstance(quote, dict):
        preferred = quote.get("step", preferred)
        quote = quote.get("quote") or quote.get("text") or ""
    quote = str(quote or "")
    evidence = {"quote": quote, "step": None, "matched": False, "original_matched": False,
                "source_kind": "unlocated"}
    if not quote:
        return evidence
    limit = min(len(trace.messages) - 1, through) if type(through) is int else len(trace.messages) - 1
    order = ([preferred] if type(preferred) is int else []) + ([] if exact_step else list(range(limit + 1)))
    steps = [step for step in dict.fromkeys(order) if type(step) is int and 0 <= step <= limit]
    for step in steps:
        start = trace.messages[step].content.find(quote)
        if start >= 0:
            return {**evidence, "step": step, "start": start, "end": start + len(quote),
                    "matched": True, "original_matched": True, "source_kind": "original",
                    **evidence_field(trace.messages[step], start, start + len(quote))}
    if not exact_step:
        for source in trace.runtime_inputs:
            if source.available_from <= limit and quote in source.content:
                return {**evidence, "source_id": source.source_id, "matched": True,
                        "original_matched": True, "source_kind": "runtime"}
        for source_id, text in (("task_description", trace.task_description),
                                ("agent_framework_description", trace.agent_framework_description)):
            if quote in text:
                return {**evidence, "source_id": source_id, "matched": True,
                        "original_matched": True, "source_kind": "task" if source_id == "task_description" else "framework"}
    if not pool:
        return evidence
    # Only TrajDebug supplies compressed views. Other engines need no tier policy.
    from .engines.trajdebug.input import TIERS, detector_tier

    matches = []
    for step in steps:
        tiers = (detector_tier(trace, pool, step, focus),) if type(focus) is int else TIERS
        for tier in tiers:
            text = pool.get(str(step), {}).get(tier, "")
            start = text.find(quote)
            if start >= 0:
                matches.append({"step": step, "tier": tier, "start": start, "end": start + len(quote)})
    if matches:
        return {**evidence, "step": matches[0]["step"], "matched": True, "source_kind": "compressed",
                "view_matches": matches,
                "view_scope": "detector_input" if type(focus) is int else "compression_pool"}
    return evidence


def summarize_evidence(triggers, instances, evidence=()):
    records = [t[key] for t in triggers for key in ("commitment", "reference") if t.get(key)]
    records.extend(e for item in instances for e in item.get("lifecycle_evidence") or [])
    records.extend(evidence)
    return {"total": len(records), "original": sum(bool(e.get("original_matched")) for e in records),
            "compressed": sum(e.get("source_kind") == "compressed" for e in records),
            "unlocated": sum(not e.get("matched") for e in records)}
