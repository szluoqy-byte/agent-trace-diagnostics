"""Summarize stored provenance and map DeepAgent spans to canonical steps."""

from .adapters.deepagent import finish_reason, span_kind, span_timeline, span_title
from .diagnostic_content import obj
from .models import trajectory_format
from .registry import registered_adapters


def trace_with_source_summary(trace, *, include_gdeclaw=False):
    data = trace["data"]
    if source := data.get("adapter_source"):
        adapter = registered_adapters().get(trajectory_format(data))
        summary = {"version": source["version"], "has_calls": bool(source.get("calls") or (adapter and adapter.execution))}
        return {**trace, "data": {**data, "adapter_source": summary}}
    if (gdeclaw := data.get("gdeclaw")) and not include_gdeclaw:
        summary = {"session_id": gdeclaw["session_id"], "record_count": len(gdeclaw["records"]),
                   "warnings": gdeclaw["warnings"]}
        if archive := gdeclaw.get("archive"):
            summary["archive"] = {key: value for key, value in archive.items() if key != "content_base64"}
        return {**trace, "data": {**data, "gdeclaw": summary}}
    source = data.get("deepagent")
    if not source:
        return trace
    summary = {"trace_id": source["trace_id"], "span_count": len({span["span_id"] for span in source["spans"]})}
    return {**trace, "data": {**trace["data"], "deepagent": summary}}


def span_display_layout(spans):
    by_id = {span["span_id"]: span for span in spans}
    try:
        ordered_ids = [span_id for span_id, event in span_timeline(by_id) if event == "start"]
    except ValueError:
        # Historical imports can contain cycles accepted by older converters.
        ordered_ids = sorted(by_id, key=lambda span_id: (by_id[span_id]["start_time"], span_id))
    origin = min((span["start_time"] for span in by_id.values()), default=0)
    depths = {}
    for span_id in ordered_ids:
        span = by_id[span_id]
        depth = depths.get(span.get("parent_id"), -1) + 1
        depths[span_id] = depth
        yield span, span["start_time"] - origin, span["end_time"] - origin, depth


def deepagent_sources(trace):
    if not trace.deepagent:
        return {}
    spans = {span["span_id"]: span for span in trace.deepagent.spans}
    by_span = {}
    for message in trace.messages:
        span_id, _, _ = message.source_step.rpartition(":")
        if span_id in spans:
            by_span[span_id] = message.step
    sources, owners = {}, {}
    for span, _, _, _ in span_display_layout(spans.values()):
        span_id = span["span_id"]
        kind = span_kind(span, obj(span.get("attributes")))
        name = span.get("span_name") if kind == "AGENT" else owners.get(span.get("parent_id"))
        owners[span_id] = name
        if span_id not in by_span:
            continue
        parent_step = by_span.get(span.get("parent_id"))
        sources[by_span[span_id]] = (span_id, kind, name, parent_step)
    return sources


def source_nodes(spans):
    nodes = []
    for span, start_offset, end_offset, depth in span_display_layout(spans):
        attrs = obj(span.get("attributes"))
        kind = span_kind(span, attrs)
        duration = span.get("duration")
        if type(duration) not in (int, float) or not 0 <= duration < 2**64:
            duration = span["end_time"] - span["start_time"]
        status_code = span.get("status_code")
        finish = finish_reason(kind, attrs, obj(span.get("span_output")))
        nodes.append({"span_id": span["span_id"], "title": span_title(span, kind), "kind": kind,
                      "duration_us": duration if 0 <= duration < 2**64 else None,
                      "start_offset_us": start_offset if start_offset < 2**64 else None,
                      "end_offset_us": end_offset if start_offset <= end_offset < 2**64 else None,
                      "depth": depth,
                      "status_code": status_code if type(status_code) in (str, int) else None,
                      "finish_reason": finish if isinstance(finish, str) else None})
    return nodes


def source_bundle(data):
    source = data["deepagent"]
    mappings = []
    for message in data["messages"]:
        span_id, separator, field = message["source_step"].rpartition(":")
        if separator and field in {"span_start", "span", "span_input", "span_output"}:
            mappings.append({"step": message["step"], "span_id": span_id, "field": field})
    return {**source, "nodes": source_nodes(source["spans"]), "message_sources": mappings}
