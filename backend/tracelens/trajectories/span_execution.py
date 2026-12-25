"""Native spans and observations from OTLP and DeepAgent captures."""

from .adapters.deepagent import error_signal, span_error
from .adapters.otel_genai import INPUT, OUTPUT, SYSTEM, _attributes, response_finish, wrapper_ids
from .agent_identity import is_subagent
from .deepagent_observations import observed_tools
from .diagnostic_content import decoded, obj
from .execution_model import Event, SourceRef, Span, StepSource, captured_span, execution
from .sources import source_bundle, span_display_layout


def deepagent_execution(data, hydrate=False):
    bundle = source_bundle(data)
    spans = {span["span_id"]: span for span in bundle["spans"]}
    calls = []
    for node in bundle["nodes"]:
        span = spans[node["span_id"]]
        attrs = obj(span.get("attributes"))
        output = obj(span.get("span_output"))
        error = span_error(attrs, output)
        calls.append({
            **node,
            "subagent": node["kind"] == "AGENT" and is_subagent(span),
            "deepagent_error": error_signal(span, attrs, node["finish_reason"], error),
            "parent_id": span.get("parent_id"),
            "input": span.get("span_input"),
            "output": span.get("span_output"),
            "raw": span,
        })
    origin_us = min((span["start_time"] for span in spans.values()), default=0)
    view = {
        "calls": calls,
        "message_sources": [{**source, "primary": True} for source in bundle["message_sources"]],
        # Some DeepAgent exports use a relative clock. Only expose an epoch-scale origin.
        "time_origin_unix_us": origin_us if 10**15 <= origin_us < 10**17 else None,
    }
    normalized = []
    for call in calls:
        raw = call["raw"]
        attrs = obj(raw.get("attributes")).copy()
        if call["kind"] == "LLM":
            model = obj(call["input"]).get("model") or attrs.get("gen_ai.model_name")
            if model:
                attrs.setdefault("gen_ai.request.model", model)
        elif call["kind"] == "AGENT" and raw.get("service_name"):
            attrs.setdefault("gen_ai.agent.name", raw["service_name"])
        resource = {"service.name": raw["service_name"]} if raw.get("service_name") else {}
        normalized.append(captured_span(
            call, (SourceRef(call["span_id"]),), view["time_origin_unix_us"], attributes=attrs,
            name=raw.get("span_name") if isinstance(raw.get("span_name"), str) else None, resource=resource,
        ))
    # A result in a later request is evidence of observation, never of a measured tool runtime.
    events = []
    for row in observed_tools(calls):
        events.append(Event(
            name="gen_ai.tool.message", span_id=row["owner"], evidence_kind="observed",
            source_refs=(SourceRef(row["request"]["span_id"], "/span_output"),
                         SourceRef(row["observation"]["span_id"], "/span_input")),
            attributes={"gen_ai.tool.call.id": row["tool_call_id"], "gen_ai.tool.name": row["name"],
                        "gen_ai.tool.call.arguments": row["arguments"], "gen_ai.tool.call.result": row["result"]},
        ))
    edges = (StepSource(**row, source_ref=SourceRef(row["span_id"], "/" + row["field"]
                        if row["field"] in ("span_input", "span_output") else "")) for row in view["message_sources"])
    return execution(data, bundle["trace_id"], view, normalized, events, edges=edges)


def replayable_otel(attrs):
    if attrs.get("gen_ai.operation.name") in {"execute_tool", "invoke_agent", "invoke_workflow", "create_agent", "embeddings"}:
        return False
    inputs = decoded(attrs.get(INPUT))
    return isinstance(inputs, list) and bool(inputs)


def otel_execution(data, hydrate=False):
    spans = []
    for record in data["otel"]["spans"]:
        raw = record["span"]
        spans.append({
            "span_id": raw["spanId"].lower(),
            "parent_id": (raw.get("parentSpanId") or "").lower() or None,
            "start_time": int(raw["startTimeUnixNano"]),
            "end_time": int(raw["endTimeUnixNano"]),
            "raw": raw, "record": record,
        })
    calls, normalized, events, positions = [], [], [], {}
    for span, start, end, depth in span_display_layout(spans):
        raw = span["raw"]
        attrs = _attributes(raw.get("attributes", []))
        tool = attrs.get("gen_ai.operation.name") == "execute_tool"
        status = raw.get("status")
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
            "finish_reason": response_finish(attrs),
            "input": attrs.get("gen_ai.tool.call.arguments") if tool else attrs.get(INPUT, attrs.get(SYSTEM)),
            "output": attrs.get("gen_ai.tool.call.result") if tool else attrs.get(OUTPUT),
            "raw": raw,
        })
        key, record = span["span_id"], span["record"]
        positions[key] = {row["key"]: i for i, row in enumerate(raw.get("attributes", []))}
        normalized.append(Span(
            span_id=key, parent_span_id=span["parent_id"], name=calls[-1]["title"], kind=raw.get("kind"),
            start_time_unix_nano=span["start_time"], end_time_unix_nano=span["end_time"],
            status=status if isinstance(status, dict) else {}, attributes=attrs,
            resource=record.get("resource", {}), scope=record.get("scope", {}),
            links=tuple(raw["links"]) if isinstance(raw.get("links"), list) else (),
            source_refs=(SourceRef(key),), _packet=calls[-1],
        ))
        for index, event in enumerate(raw["events"] if isinstance(raw.get("events"), list) else ()):
            # Earlier import versions did not validate optional event data.
            if not isinstance(event, dict) or not isinstance(event.get("name"), str):
                continue
            try:
                timestamp = int(event["timeUnixNano"]) if "timeUnixNano" in event else None
                attributes = _attributes(event.get("attributes", []))
            except (TypeError, ValueError, OverflowError):
                continue
            events.append(Event(
                span_id=key, name=event["name"], attributes=attributes,
                time_unix_nano=timestamp,
                source_refs=(SourceRef(key, f"/events/{index}"),),
            ))
    edges = []
    for message in data["messages"]:
        refs = message.get("source_refs") or []
        primary = next((ref for ref in refs if ref["attribute"] == "gen_ai.tool.call.result"), None)
        if primary is None and refs:
            primary = refs[0]
        for ref in refs:
            key, field = ref["span_id"].lower(), ref["attribute"]
            position = positions.get(key, {}).get(field)
            path = f"/attributes/{position}/value" if position is not None else ""
            edges.append(StepSource(message["step"], key, field, ref is primary,
                                    SourceRef(key, path), ref.get("message_index")))
    wrappers = wrapper_ids(edges)
    for call, span in zip(calls, normalized):
        call["has_request"] = span.span_id not in wrappers and replayable_otel(span.attributes)
    origin_ns = min((span["start_time"] for span in spans), default=0)
    view = {"calls": calls, "time_origin_unix_us": origin_ns // 1000 if spans else None}
    return execution(data, data["otel"]["trace_id"], view, normalized, events, edges=edges)
