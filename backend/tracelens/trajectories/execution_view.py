"""Project persisted span sources into the workbench call viewer."""

from tracelens.trajectories.sources import source_bundle, span_display_layout
from tracelens.trajectories.adapters.deepagent import obj
from tracelens.trajectories.adapters.otel_genai import INPUT, OUTPUT, SYSTEM, _attributes
from tracelens.trajectories.gdeclaw_view import build_gdeclaw_view, mapped_record_number


def _deepagent_execution(data):
    bundle = source_bundle(data)
    spans = {span["span_id"]: span for span in bundle["spans"]}
    calls = []
    for node in bundle["nodes"]:
        span = spans[node["span_id"]]
        calls.append({
            **node,
            "title": str(span.get("span_name") or "").strip() or node["title"],
            "parent_id": span.get("parent_id"),
            "input": span.get("span_input"),
            "output": span.get("span_output"),
            "raw": span,
        })
    return {"calls": calls, "message_sources": [
        {**source, "primary": True} for source in bundle["message_sources"]
    ]}


def _otel_execution(data):
    spans = []
    for record in data["otel"]["spans"]:
        raw = record["span"]
        spans.append({
            "span_id": raw["spanId"].lower(),
            "parent_id": (raw.get("parentSpanId") or "").lower() or None,
            "start_time": int(raw["startTimeUnixNano"]),
            "end_time": int(raw["endTimeUnixNano"]),
            "raw": raw,
        })
    calls = []
    for span, start, end, depth in span_display_layout(spans):
        raw = span["raw"]
        attrs = _attributes(raw.get("attributes", []))
        tool = attrs.get("gen_ai.operation.name") == "execute_tool"
        status = raw.get("status")
        reasons = attrs.get("gen_ai.response.finish_reasons")
        calls.append({
            "span_id": span["span_id"],
            "parent_id": span["parent_id"],
            "title": raw.get("name") or span["span_id"],
            "kind": attrs.get("gen_ai.operation.name") or raw.get("kind") or "span",
            # Subtract as integers before converting, preserving sub-microsecond intervals.
            "start_offset_us": start / 1000,
            "end_offset_us": end / 1000,
            "duration_us": (end - start) / 1000,
            "depth": depth,
            "status_code": status.get("code") if isinstance(status, dict) else None,
            "finish_reason": ", ".join(map(str, reasons)) if isinstance(reasons, list) else reasons,
            "input": attrs.get("gen_ai.tool.call.arguments") if tool else attrs.get(INPUT, attrs.get(SYSTEM)),
            "output": attrs.get("gen_ai.tool.call.result") if tool else attrs.get(OUTPUT),
            "raw": raw,
        })
    mappings = []
    for message in data["messages"]:
        refs = message.get("source_refs") or []
        primary = next((ref for ref in refs if ref["attribute"] == "gen_ai.tool.call.result"), None)
        if primary is None and refs:
            primary = refs[0]
        mappings.extend({
            "step": message["step"],
            "span_id": ref["span_id"].lower(),
            "field": ref["attribute"],
            "primary": ref is primary,
        } for ref in refs)
    return {"calls": calls, "message_sources": mappings}


def execution_view(data):
    if data.get("deepagent"):
        return _deepagent_execution(data)
    if data.get("otel"):
        return _otel_execution(data)
    if data.get("gdeclaw"):
        return build_gdeclaw_view(data)
    return {"calls": [], "message_sources": []}


def _recorded_issue(call, data):
    """Only flag explicit execution signals, independent of the task's business outcome."""
    status = str(call["status_code"]).lower()
    finish = str(call["finish_reason"]).lower().replace("-", "_")
    # GDEClaw already classifies failures from its indexed event metadata.
    output = {} if data.get("gdeclaw") else obj(call.get("output"))
    if (status in ("timeout", "timed_out") or finish == "timeout" or output.get("timed_out") is True
            or str(output.get("error")).lower() in ("timeout", "timed_out")):
        return "timeout"
    if finish == "content_filter":
        return "content_filter"
    if (status in ("error", "failed", "status_code_error") or finish in ("error", "failed")
            or (data.get("otel") and status == "2") or output.get("success") is False
            or output.get("isError") is True or output.get("error")):
        return "error"
    return None


def workbench_execution(data, *, summary):
    """Keep call identity and ordering without resolving archive bodies for the overview."""
    gdeclaw = data.get("gdeclaw")
    view = build_gdeclaw_view(data, hydrate=False) if summary and gdeclaw else execution_view(data)
    for call in view["calls"]:
        call["recorded_issue"] = _recorded_issue(call, data)
    if gdeclaw:
        _event_labels(data, view["message_sources"])
    if summary:
        fields = ("span_id", "title", "kind", "duration_us", "recorded_issue")
        view["calls"] = [{key: call[key] for key in fields} for call in view["calls"]]
    return view


def _event_labels(data, mappings):
    """Attach recorded lifecycle facts to the UI mapping, independent of diagnosis text."""
    records = data["gdeclaw"]["records"]
    for link in mappings:
        number = mapped_record_number(data, link["step"])
        if number is None:
            continue
        event = records[number - 1]
        link["event_type"] = event["type"]
        info = event.get("data")
        if not isinstance(info, dict):
            continue
        execution = info.get("execution")
        if isinstance(execution, dict) and type(execution.get("exit_code")) is int:
            link["exit_code"] = execution["exit_code"]
        if event["type"].startswith("approval.") and isinstance(info.get("decision"), str):
            link["decision"] = info["decision"][:80]
