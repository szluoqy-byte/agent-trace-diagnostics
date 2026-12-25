"""Group GDEClaw lifecycle events for the shared call viewer."""

import json
import math
from base64 import b64decode
from collections import defaultdict
from datetime import datetime, timezone

from ..body_references import BODY
from ..diagnostic_content import obj, payload
from ..execution_model import Event, SourceRef, StepSource, captured_span, execution, execution_view
from ..execution_view import public_view, recorded_issue
from ..span_layout import span_display_layout
from .blobs import BlobResolver, open_archive
from .events import event_failed, object_value, ordered_records
from .performance import PERFORMANCE_FIELDS, capture_performance
from .reader import read_gdeclaw

LIFECYCLES = {"AGENT", "LLM", "TOOL", "COMPACTION", "APPROVAL"}
START = (".started", ".requested")
END = (".completed", ".error", ".failed", ".skipped", ".resolved", ".cancelled", ".timeout")
RESTART = (*START, ".queued")


def text_id(value):
    return value if isinstance(value, str) and value else None


def event_key(record, number):
    kind, trace = record["type"], text_id(record.get("trace"))
    data = object_value(record.get("data"))
    if kind.startswith("trace."):
        return "AGENT", trace, trace or number
    if kind.startswith("model.call."):
        return "LLM", trace, text_id(record.get("call")) or number
    for prefix, category, field in (("tool.", "TOOL", "tool_call_id"),
                                     ("context.compaction.", "COMPACTION", "compaction_id"),
                                     ("approval.", "APPROVAL", "request_id")):
        if kind.startswith(prefix):
            return category, trace, text_id(data.get(field)) or number
    return kind, trace, number


def timestamp_us(value):
    try:
        if type(value) in (int, float) or (isinstance(value, str) and value.isdecimal()):
            return milliseconds_us(value)
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                elapsed = stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)
                return (elapsed.days * 86400 + elapsed.seconds) * 1000000 + elapsed.microseconds
    except (ValueError, OverflowError):
        pass
    return None


def milliseconds_us(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
        if math.isfinite(number) and 0 <= number < 2**53:
            return round(number * 1000)
    except (ValueError, OverflowError):
        pass
    return None


def payload_field(events, *keys):
    for record in events:
        data = object_value(record.get("data"))
        for key in keys:
            if data.get(key) is not None:
                return data[key]
    return None


def parent_id_for(key, events, invocations, trace_nodes, position):
    kind, trace, _ = key
    if kind == "AGENT":
        parent = next((text_id(row.get("parent_trace")) for row in events if text_id(row.get("parent_trace"))), None)
        return trace_nodes.get(parent) if parent != trace else None
    if kind == "TOOL":
        for row in events:
            models = invocations.get(("LLM", trace, text_id(row.get("call"))), [])
            if model := next((span_id for start, span_id in reversed(models) if start <= position), None):
                return model
    if kind == "APPROVAL":
        tools = invocations.get(("TOOL", trace, text_id(payload_field(events, "tool_call_id"))), [])
        if tools:
            return next((span_id for start, span_id in reversed(tools) if start <= position), tools[0][1])
    return trace_nodes.get(trace)


def build_gdeclaw_view(data, *, hydrate=True):
    if hydrate and (archive := data["gdeclaw"].get("archive")):
        if archive.get("indexed"):
            return grouped_calls(data)
        if archive.get("events_inlined"):
            events = {int(message["source_step"].removeprefix("gdeclaw:")): json.loads(message["content"])
                      for message in data["messages"]}
            return grouped_calls(data, inlined_events=events)
        with open_archive(b64decode(archive["content_base64"])) as bundle:
            return grouped_calls(data, resolver=BlobResolver(bundle, archive["event_path"], bounded_view=True))
    return grouped_calls(data)


def mapped_record_number(data, step):
    source = data.get("gdeclaw")
    if not source or not 0 <= step < len(data["messages"]):
        return None
    number = data["messages"][step]["source_step"].removeprefix("gdeclaw:")
    return int(number) if number.isdecimal() and 1 <= int(number) <= len(source["records"]) else None


def performance_steps(data):
    source = data["gdeclaw"]
    steps = []
    for message in data["messages"]:
        if not (number := mapped_record_number(data, message["step"])):
            continue
        record = source["records"][number - 1]
        available = record.get("_has_performance")
        if available is None:
            # Older ZIP indexes only stored elapsed time.
            available = capture_performance(object_value(record.get("data"))) or (
                source.get("archive") and record["type"].startswith(("model.call.", "tool.", "trace.", "context.compaction."))
            )
        if available:
            steps.append(message["step"])
    return steps


def step_performance(data, step):
    if not (number := mapped_record_number(data, step)):
        return None
    with read_gdeclaw(data["gdeclaw"]) as reader:
        raw = reader.raw(number)
        body = object_value(raw.get("data"))
        if BODY in body:
            event, _ = reader.event(number, PERFORMANCE_FIELDS | {"response", "execution"}, follow_messages=False, record=raw)
            body = object_value(event.get("data"))
    return capture_performance(body)


def archived_event_packet(data, step):
    """Resolve one displayed packet against its original archive."""
    source = data.get("gdeclaw")
    if not source or not source.get("archive") or not (number := mapped_record_number(data, step)):
        return None
    with read_gdeclaw(source) as reader:
        event, _ = reader.event(number)
    return {"step": step, "event": payload({key: value for key, value in event.items() if key not in {"chat_id", "user_id"}})}


def grouped_calls(data, *, inlined_events=None, resolver=None):
    source = data["gdeclaw"]
    invocations = defaultdict(list)
    groups = {}
    order_by_record = {}
    for position, (number, record) in enumerate(ordered_records(source["records"])):
        key = event_key(record, number)
        instances = invocations[key]
        kind = record["type"]
        previous = groups[instances[-1][1]][1] if instances else []
        # Some exporters reuse a call ID for a later invocation in the same trace.
        if not previous or (
            key[0] in {"LLM", "TOOL", "COMPACTION", "APPROVAL"}
            and kind.endswith(RESTART)
            and previous[-1][1]["type"].endswith(END)
        ):
            span_id = f"gdeclaw-{number}"
            instances.append((position, span_id))
            groups[span_id] = (key, [])
        groups[instances[-1][1]][1].append((number, record))
        order_by_record[number] = position

    trace_nodes = {trace: entries[0][1] for (kind, trace, _), entries in invocations.items()
                   if kind == "AGENT" and trace}
    times = [stamp for record in source["records"] if (stamp := timestamp_us(record.get("time"))) is not None]
    origin = min(times, default=0)
    calls_by_id, ordering, by_record = {}, {}, {}
    for span_id, (key, indexed) in groups.items():
        numbers, events = zip(*indexed)
        kind, _, _ = key
        first, last = (order_by_record[numbers[0]], order_by_record[numbers[-1]])
        if inlined_events is not None:
            captured = [inlined_events.get(number, event) for number, event in indexed]
        elif resolver:
            captured = [resolver.expand(event)[0] for event in events]
        else:
            captured = events
        parent_id = parent_id_for(key, events, invocations, trace_nodes, first)
        start_event = next(((number, row) for number, row in indexed
                            if row["type"].endswith(START)), None)
        end_event = next(((number, row) for number, row in reversed(indexed)
                          if row["type"].endswith(END)), None)
        is_point = kind not in LIFECYCLES
        start_record = indexed[0] if is_point else start_event
        end_record = indexed[-1] if is_point else end_event
        start = timestamp_us(start_record[1].get("time")) if start_record else None
        end = timestamp_us(end_record[1].get("time")) if end_record else None
        duration = milliseconds_us(payload_field(reversed(events), "duration_ms"))
        if start is not None and end is not None and end < start:
            end = None
        if duration is None and start is not None and end is not None:
            duration = end - start
        title = payload_field(events, "tool_name", "model") or next(
            (row.get("agent") for row in events if kind == "AGENT" and text_id(row.get("agent"))), events[0]["type"])
        output = payload_field(reversed(captured), "response", "output", "message", "summary")
        status = payload_field(reversed(events), "status", "state", "decision")
        finish = object_value(output).get("finished_reason")
        calls_by_id[span_id] = {
            "span_id": span_id, "parent_id": parent_id, "title": str(title), "kind": kind,
            "duration_us": duration, "start_offset_us": start - origin if start is not None else None,
            "end_offset_us": end - origin if end is not None else None,
            "status_code": "error" if any(event_failed(row) for row in events) else text_id(status),
            "finish_reason": text_id(finish), "input": payload_field(captured, "input", "messages"),
            "output": output, "raw": {"records": list(events)},
            "records": list(numbers),
            "has_input": any(row.get("_has_input") for row in events)
            or payload_field(events, "input", "messages") is not None,
            "has_output": any(row.get("_has_output") for row in events)
            or payload_field(events, "response", "output", "message", "summary") is not None,
            "start_order": order_by_record[start_record[0]] if start_record else None,
            "end_order": order_by_record[end_record[0]] if end_record else None,
        }
        if kind == "LLM":
            calls_by_id[span_id]["has_request"] = any(
                row.get("_has_request") or any(key in object_value(row.get("data")) for key in ("messages", "input", "request"))
                for row in events if row["type"] == "model.call.started"
            )
        if (inlined_events is not None or resolver) and kind == "AGENT":
            completion = next((event for event in reversed(captured) if event["type"] == "trace.completed"), None)
            if completion and completion not in events:
                calls_by_id[span_id]["resolved_completion"] = completion
        # Sequence orders the view only; real time fields above stay nullable.
        ordering[span_id] = {"span_id": span_id, "parent_id": parent_id, "start_time": first, "end_time": last}
        by_record.update({number: span_id for number in numbers})
    calls = [{**calls_by_id[span["span_id"]], "depth": depth}
             for span, _, _, depth in span_display_layout(ordering.values())]
    mappings = []
    for message in data["messages"]:
        record = message["source_step"].removeprefix("gdeclaw:")
        if record.isdecimal() and int(record) in by_record:
            mappings.append({"step": message["step"], "span_id": by_record[int(record)], "field": "record", "primary": True})
    return {"calls": calls, "message_sources": mappings, "time_origin_unix_us": origin if times else None}


def gdeclaw_execution(data, hydrate=False):
    """Keep all original events. Only lifecycle groups describe actual spans."""
    source = data["gdeclaw"]
    view = build_gdeclaw_view(data, hydrate=hydrate)
    spans, owners = [], {}
    for call in view["calls"]:
        lifecycle = call["kind"] in LIFECYCLES
        for number in call["records"]:
            owners[number] = call["span_id"] if lifecycle else call["parent_id"]
        if not lifecycle:
            continue
        attrs = {}
        for row in call["raw"]["records"]:
            fields = object_value(row.get("data"))
            for name, key in (("tool_call_id", "gen_ai.tool.call.id"), ("tool_name", "gen_ai.tool.name"),
                              ("model", "gen_ai.request.model"), ("agent_id", "gen_ai.agent.id")):
                if fields.get(name):
                    attrs.setdefault(key, fields[name])
            if row.get("agent"):
                attrs.setdefault("gen_ai.agent.name", row["agent"])
        refs = tuple(SourceRef(number) for number in call["records"])
        spans.append(captured_span(call, refs, view["time_origin_unix_us"], attributes=attrs))
    events = []
    for number, row in ordered_records(source["records"]):
        timestamp = timestamp_us(row.get("time"))
        events.append(Event(
            name=row["type"], span_id=owners[number], sequence=row["seq"],
            time_unix_nano=timestamp * 1000 if timestamp is not None else None,
            source_refs=(SourceRef(number),), attributes=object_value(row.get("data")),
        ))
    edges = (StepSource(**row, source_ref=SourceRef(mapped_record_number(data, row["step"])))
             for row in view["message_sources"])
    return execution(data, source["session_id"], view, spans, events, edges=edges)


def gdeclaw_sources(trace):
    if not trace.gdeclaw:
        return {}
    view = execution_view(trace.model_dump(), hydrate=False)
    first_steps = {}
    for item in view["message_sources"]:
        first_steps.setdefault(item["span_id"], item["step"])
    owners = {}
    calls = {}
    for call in view["calls"]:
        span_id, parent = call["span_id"], call["parent_id"]
        owner = next((text_id(row.get("agent")) or text_id(object_value(row.get("data")).get("agent_id"))
                      for row in call["raw"]["records"]
                      if text_id(row.get("agent")) or text_id(object_value(row.get("data")).get("agent_id"))), None)
        owners[span_id] = owner or owners.get(parent)
        calls[span_id] = (call["kind"], parent)
    sources = {}
    for link in view["message_sources"]:
        span_id, step = link["span_id"], link["step"]
        kind, parent = calls[span_id]
        earlier = first_steps.get(parent)
        sources[step] = (span_id, kind, owners[span_id], earlier if earlier is not None and earlier < step else None)
    return sources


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


def _gdeclaw_milestone(records, call):
    """Use only persisted index facts, never load bodies or infer delivery from success."""
    for number in call["records"]:
        event = records[number - 1]
        kind = event["type"]
        info = obj(event.get("data"))
        if kind == "message.observed" and obj(info.get("message")).get("role") == "user":
            return "user"
        if kind == "context.compaction.completed" and info.get("changed") is not False:
            return "compaction"
        if kind == "context.input_changed":
            before, after = info.get("before_count"), info.get("after_count")
            reason = info.get("reason")
            if (info.get("changed") is True or (before is not None and after is not None and before != after)
                    or reason and reason != "unknown"):
                return "context"
    return None


def gdeclaw_presentation(data, execution, summary):
    view = execution.as_view()
    source = data["gdeclaw"]
    _event_labels(data, view["message_sources"])
    for call in view["calls"]:
        # Lifecycle status is already in the index. Do not inspect archived bodies for a summary.
        call["recorded_issue"] = recorded_issue(call, inspect_output=False)
        call["milestone"] = _gdeclaw_milestone(source["records"], call)
        if source.get("archive"):
            for key in ("raw", "resolved_completion", "records"):
                call.pop(key, None)
    if not summary:
        view["performance_steps"] = performance_steps(data)
    return public_view(view, summary, "milestone", "parent_id")
