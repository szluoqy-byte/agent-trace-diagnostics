"""Build an evidence-oriented input while keeping source event numbering."""

import hashlib
import json

from tracelens.trajectories.adapters.deepagent import decoded, payload
from tracelens.trajectories.adapters.gdeclaw import blob_count, event_failed, event_message, object_value, tool_evidence_result
from tracelens.trajectories.adapters.gdeclaw_blobs import (
    ArchiveBodyLimit, BlobResolver, BODY, FIELDS as BLOB_FIELDS, MESSAGE_LISTS, UNAVAILABLE,
)
from tracelens.trajectories.gdeclaw_performance import without_performance
from tracelens.trajectories.gdeclaw_reader import read_gdeclaw
from tracelens.trajectories.gdeclaw_view import build_gdeclaw_view


PROJECTION_VERSION = "gdeclaw-evidence-v5"
BODY_BYTES = 128 * 1024
ROW_BYTES = 12 * 1024
FIELDS = {
    "session.header": (),
    "trace.started": ("input", "goal"),
    "trace.completed": ("output", "response", "result", "structured_output", "status", "error"),
    "message.observed": ("message",),
    "model.call.started": ("messages", "input", "request", "toolset_ref", "model_config_ref", "structured_output"),
    "model.call.completed": ("response", "output", "structured_output", "error"),
    "context.input_changed": ("reason", "summary", "before_count", "after_count"),
    "file_changes.summary": ("file_count", "snapshot_rolled_back", "degraded_files"),
}
CORE_FIELDS = ("input", "arguments", "response", "output", "result", "decision", "error", "status", "state", "summary")
MESSAGE_FIELDS = ("role", "content", "parts", "name", "tool_call_id", "tool_calls", "function_call", "refusal",
                  "finished_reason", "finish_reason", "structured_output", "error", "is_last", UNAVAILABLE)
SIGNAL_FIELDS = {"error", "execution", "state", "status", "decision", "finish_reason", "finished_reason"}
MODEL_CONTEXT_FIELDS = {"system", "system_instructions", "toolset", "tools", "model_config", "tool_choice",
                        "response_format", "max_tokens", "max_completion_tokens", "temperature", "top_p", "reasoning_effort"}
MODEL_REQUEST_FIELDS = MODEL_CONTEXT_FIELDS | {"messages", "model"}
TOOL_PAYLOAD_FIELDS = {"input", "arguments", "response", "output", "result"}


def json_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def compact_message(value):
    if not isinstance(value, dict):
        return value
    if "role" not in value and isinstance(value.get("message"), dict):
        value = value["message"]
    return {key: value[key] for key in MESSAGE_FIELDS if value.get(key) is not None} or value


def evidence_identity(value):
    if isinstance(value, str):
        digest = hashlib.sha256(b"text:")
        digest.update(value.encode())
        return digest.digest()
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(encoded).digest()


def selected_fields(kind, focused):
    if kind.startswith("context.compaction."):
        return SIGNAL_FIELDS | {"summary", "reason", "trigger", "changed", "before_count", "after_count", "messages_count"}
    fields = set(FIELDS.get(kind, CORE_FIELDS)) | {"tool_name", "model"} | SIGNAL_FIELDS
    if kind == "context.input_changed" and focused:
        fields.update(("removed_message_refs", "after_message_refs"))
    if kind == "model.call.started":
        fields.update(MODEL_CONTEXT_FIELDS)
    return fields


def repeated_message_ranges(reused):
    """Group consecutive occurrences that point to consecutive source messages."""
    ranges = []
    for current, (step, path) in reused:
        prefix, _, index = path.rpartition("/")
        index = int(index) if index.isdecimal() else None
        if ranges:
            start, end, prior_step, prior_path, prior_prefix, source_start, source_end = ranges[-1]
            if (current == end + 1 and step == prior_step and index is not None
                    and source_end is not None and index == source_end + 1 and prefix == prior_prefix):
                ranges[-1] = (start, current, step, prior_path, prefix, source_start, index)
                continue
        ranges.append((current, current, step, path, prefix, index, index))
    return "; ".join(f"[{start}{f'–{end}' if end != start else ''}] from step #{step} {path}"
                     + (f"…/{source_end}" if source_end != source_start else "")
                     for start, end, step, path, _, source_start, source_end in ranges)


def message_blocks(value, field_path, scope, seen, pending):
    entries = value if isinstance(value, list) else [value]
    reused, linked = [], []
    for i, entry in enumerate(entries):
        path = field_path + (f"/{i}" if isinstance(value, list) else "")
        if isinstance(entry, dict) and "message_event_id" in entry:
            if (step := entry.get("_linked_step")) is not None:
                linked.append(f"[{i}] from step #{step}")
            else:
                yield path, "Recorded message body unavailable in this context"
            continue
        compact = compact_message(entry)
        if blob_count(compact):
            yield path, json_text(compact)
            continue
        identity = (scope, "message", evidence_identity(compact))
        if (prior := seen.get(identity)) is not None:
            reused.append((i, prior))
        else:
            pending[path] = identity
            yield path, json_text(compact)
    if reused:
        yield field_path, f"Repeated context (snapshot size {len(entries)}): {repeated_message_ranges(reused)}"
    if linked:
        yield field_path, "Recorded message references: " + "; ".join(linked)


def evidence_blocks(event, seen, pending, tool_call, operation):
    kind = event["type"]
    scope = evidence_scope(event)
    data = object_value(payload(event.get("data")))
    locations = {}
    if kind == "model.call.started":
        request = object_value(data.pop("request", None))
        if request:
            for field, value in request.items():
                if field in MODEL_REQUEST_FIELDS and field not in data:
                    data[field] = value
                    locations[field] = f"/data/request/{field}"
        config = object_value(data.pop("model_config", None))
        if options := object_value(config.get("parameters")):
            data["model_config"] = {key: options[key] for key in (
                "max_tokens", "max_completion_tokens", "response_format", "tool_choice", "temperature", "reasoning_effort"
            ) if key in options}
        if (isinstance(data.get("messages"), list) and data["messages"] == data.get("input")
                and evidence_identity(data["messages"]) == evidence_identity(data["input"])):
            data.pop("input")
    if kind.startswith("tool."):
        # These fields are aliases only when their captured values are identical.
        for aliases in (("input", "arguments"), ("response", "output", "result")):
            present = [key for key in aliases if data.get(key) is not None]
            if len(present) < 2:
                continue
            seen_aliases = set()
            for key in present:
                identity = evidence_identity(data[key])
                if identity in seen_aliases:
                    data.pop(key)
                else:
                    seen_aliases.add(identity)
    def evidence_priority(item):
        key, _ = item
        if key in SIGNAL_FIELDS:
            return 0
        return 2 if key in {"tools", "toolset", "model_config"} else 1

    for key, value in sorted(data.items(), key=evidence_priority):
        if key in {"tool_name", "model"} and value == operation:
            continue
        field_path = locations.get(key, f"/data/{key}")
        is_message = (kind in {"message.observed", "model.call.started", "trace.started"}
                      and (key in {"message", "messages"} or key == "input" and isinstance(value, list)))
        if is_message or kind == "context.input_changed" and key in MESSAGE_LISTS.values():
            yield from message_blocks(value, field_path, scope, seen, pending)
        elif value is not None and value != {} and value != []:
            if key in {"response", "output"} and kind.startswith("model.call."):
                model_response = object_value(decoded(value))
                if model_response and (key == "response" or {"role", "choices", "finish_reason"} & model_response.keys()):
                    value = without_performance(model_response)
                    if kind == "model.call.completed":
                        value = compact_message(value)
            if key == "execution":
                value = without_performance(value)
            if key in {"response", "output", "result"} and kind.startswith("tool."):
                parsed = decoded(value)
                if isinstance(value, dict) or object_value(parsed).get("type") == "tool_result":
                    value = tool_evidence_result(parsed, name=data.get("tool_name"), state=data.get("state"),
                                                 execution=data.get("execution"))
            if value == {}:
                continue
            text = json_text(value)
            repeat_scope = None
            if (kind == "model.call.started" and key in MODEL_CONTEXT_FIELDS) or (
                kind.startswith("tool.") and key in TOOL_PAYLOAD_FIELDS and len(text) > 1000
            ):
                repeat_scope = scope
            elif tool_call and key in TOOL_PAYLOAD_FIELDS:
                repeat_scope = tool_call
            if repeat_scope is not None and not text.startswith("Repeated captured ") and not blob_count(value):
                identity = (repeat_scope, key, evidence_identity(value))
                if (earlier := seen.get(identity)) is not None:
                    step, path = earlier
                    text = f"Repeated captured {key} from step #{step} {path}"
                else:
                    pending[field_path] = identity
            yield field_path, text


def message_relationships(reader, record, data, number, include_bodies):
    """Retain original occurrence order and resolve only unshared archive bodies."""
    data = data.copy()
    relationships = {}
    gaps = []

    def link(reference):
        matches = reader.earlier_messages(record, reference, number)
        if len(matches) == 1:
            return {"source_step": reader.order[matches[0]]}
        status = "ambiguous_event" if matches else "missing_event"
        gaps.append({"status": status})
        return {UNAVAILABLE: status}

    messages = data.get("messages")
    if isinstance(messages, list):
        positions = [{"index": index, **link(reference)}
                     for index, entry in enumerate(messages)
                     if isinstance(reference := object_value(entry).get("message_event_id"), str) and reference]
        if positions:
            relationships["linked_messages"] = positions
    for field in MESSAGE_LISTS:
        values = data.get(field)
        if not isinstance(values, list):
            continue
        positions, selected = [], []
        for index, ref in enumerate(values):
            if reader.resolver and reader.resolver.is_blob_reference(ref):
                selected.append(ref)
                continue
            if isinstance(ref, str) and ref:
                position = link(ref)
                positions.append({"index": index, **position})
                selected.append(position)
            else:
                selected.append(ref)
        if include_bodies:
            # Keep positional alignment without copying bodies already present in earlier messages.
            data[field] = selected
        elif positions or values:
            relationships[field.removesuffix("_refs") + "_links"] = {
                "messages": positions, "recorded_count": len(values),
            }
    return data, relationships, gaps


def evidence_scope(event):
    trace = event.get("trace")
    agent = event.get("agent")
    return (trace, None) if isinstance(trace, str) and trace else (None, agent if isinstance(agent, str) else None)


def prepare_record(reader, number, fields, focused, prior_bodies, pending_bodies):
    raw = reader.raw(number)
    kind = raw["type"]
    data = object_value(raw.get("data"))
    relationships, gaps = {}, []
    if kind.startswith("context.") or kind == "trace.completed":
        data, relationships, gaps = message_relationships(
            reader, raw, data, number, include_bodies=kind == "context.input_changed" and focused,
        )
    if kind == "model.call.started" and isinstance(data.get("request"), dict):
        data = {**data, "request": {key: value for key, value in data["request"].items() if key in MODEL_REQUEST_FIELDS}}
    body_keys = {}
    if kind.startswith("tool.") and not focused:
        data = data.copy()
        for field in ("input", "response", "output"):
            item = object_value(data.get(field))
            if item.keys() == {BODY}:
                key = (evidence_scope(raw), field, json_text(item[BODY]))
                if (prior := prior_bodies.get(key)) is not None:
                    earlier, complete = prior
                    location = f"from step #{earlier}" if complete else f"(excerpt at step #{earlier})"
                    data[field] = f"Repeated captured {field} {location}"
                    if not complete:
                        gaps.append({"status": "prior_excerpt"})
                else:
                    body_keys[field] = key
    try:
        capture, links = reader.event(number, fields, follow_messages=False, record={**raw, "data": data})
        if reader.resolver is None:
            capture, links = BlobResolver().expand(capture)
    except ArchiveBodyLimit:
        index = reader.records[number - 1]
        available = {key: value for key, value in object_value(index.get("data")).items() if key in fields}
        return {**index, "data": {**available, UNAVAILABLE: "size_limit"}}, [{"status": "size_limit"}]
    hydrated = object_value(capture.get("data"))
    if BODY in data and (kind.startswith("context.") or kind == "trace.completed"):
        hydrated, additional, extra_gaps = message_relationships(
            reader, raw, hydrated, number, include_bodies=kind == "context.input_changed" and focused,
        )
        relationships = {**relationships, **additional}
        gaps.extend(extra_gaps)
    aliases = {value for name, value in (BLOB_FIELDS | MESSAGE_LISTS).items() if name in fields}
    # A record-level blob can add keys after reader.event applies the allowlist.
    selected = {key: value for key, value in hydrated.items() if key in fields | aliases | {UNAVAILABLE}}
    if "response" not in selected:
        response = object_value(hydrated.get("response", data.get("response")))
        if response.get("success") is False or response.get("isError") is True or response.get("error"):
            selected["response"] = {key: response[key] for key in ("success", "isError", "error") if key in response}
    selected.update(relationships)
    for field, key in body_keys.items():
        if field in selected and not any(link["status"] != "resolved" for link in links):
            pending_bodies[f"/data/{field}"] = key
    request = object_value(selected.get("request"))
    for messages in (selected.get("messages"), selected.get("input"), request.get("messages")):
        if not isinstance(messages, list):
            continue
        for entry in messages:
            if isinstance(entry, dict) and isinstance(ref := entry.get("message_event_id"), str):
                entry.pop("_linked_step", None)
                matches = reader.earlier_messages(raw, ref, number)
                if len(matches) == 1:
                    entry["_linked_step"] = reader.order[matches[0]]
                else:
                    gaps.append({"status": "ambiguous_event" if matches else "missing_event"})
    return {**capture, "data": selected}, links + gaps


def no_change_note(event):
    data = object_value(event.get("data"))
    if event_failed(event) or data.get(UNAVAILABLE, False):
        return ""
    if any(data.get(key) not in (None, "", "ok", "success", "completed", "skipped") for key in ("status", "state")):
        return ""
    if (event["type"] == "context.compaction.skipped" and data.get("changed") is False
            and data.get("before_count") == data.get("after_count")
            and not any(data.get(key) for key in ("reason", "summary", "trigger"))):
        return " · context unchanged (changed=false)"
    if (event["type"] == "file_changes.summary" and type(data.get("file_count")) is int and data["file_count"] == 0
            and not (data.get("snapshot_rolled_back") or data.get("degraded_files"))):
        return " · no file changes"
    return ""


def render_blocks(header, blocks, budget):
    text = header
    ranges, omitted = [], 0
    remaining = budget
    blocks = list(blocks)
    complete = set()
    for index, (path, body) in enumerate(blocks):
        prefix = f"\n{path}\n"
        available = remaining // (len(blocks) - index)
        space = available - len(prefix.encode())
        if space < 28:
            omitted += 1
            continue
        encoded = body.encode()
        if len(encoded) <= space:
            portions = ((0, body),)
            complete.add(path)
            remaining -= len(encoded) + len(prefix.encode())
        else:
            limit = (space - 24) // 2
            head, tail = encoded[:limit].decode(errors="ignore"), encoded[-limit:].decode(errors="ignore")
            portions = ((0, head), (len(body) - len(tail), tail))
            omitted += 1
            remaining -= available
        text += prefix
        for part_index, (offset, part) in enumerate(portions):
            if part_index:
                text += "\n[… omitted …]\n"
            start = len(text)
            text += part
            if not body.startswith(("Repeated ", "Recorded message ")):
                ranges.append({"field": path, "start": start, "end": len(text), "source_start": offset})
    if omitted:
        text += f"\n[{omitted} evidence field(s) partially shown or deferred]"
    return text, ranges, omitted, complete


def project_failure_trace(trace):
    source = trace.gdeclaw.model_dump()
    call_view = build_gdeclaw_view({"gdeclaw": source, "messages": []}, hydrate=False)
    tool_calls = {number: call["span_id"] for call in call_view["calls"] if call["kind"] == "TOOL"
                  for number in call["records"]}
    count = len(trace.messages)
    errors = {message.step for message in trace.messages
              if event_failed(source["records"][int(message.source_step.split(":")[-1]) - 1])}
    anchors = errors | set(range(max(0, count - 5), count))
    anchors.update(message.step for message in trace.messages if message.role in {"system", "user"})
    focused = {neighbor for step in anchors for neighbor in range(step - 1, step + 2) if 0 <= neighbor < count}
    common = BODY_BYTES * 3 // 4
    ordinary_bytes = min(2048, common // max(1, count))
    focus_bytes = min(ROW_BYTES, (BODY_BYTES - ordinary_bytes * count) // max(1, len(focused)))
    seen, prior_bodies = {}, {}
    messages = []
    deferred = []
    with read_gdeclaw(source) as reader:
        for message in trace.messages:
            number = int(message.source_step.split(":")[-1])
            kind = reader.records[number - 1]["type"]
            fields = selected_fields(kind, message.step in focused)
            pending_messages, pending_bodies = {}, {}
            capture, links = prepare_record(reader, number, fields, message.step in focused, prior_bodies, pending_bodies)
            projected = event_message(capture, number, message.step, content="")
            header = kind if projected.name == kind else f"{kind} · {projected.name}"
            if event_failed(capture):
                header += " · recorded error"
            budget = ordinary_bytes + (focus_bytes if message.step in focused else 0)
            has_gap = any(link["status"] != "resolved" for link in links)
            note = no_change_note(capture) if not has_gap else ""
            if note:
                text, ranges, omitted, complete = header + note, [], 0, set()
            else:
                text, ranges, omitted, complete = render_blocks(
                    header, evidence_blocks(capture, seen, pending_messages, tool_calls.get(number), projected.name), budget,
                )
            for path, identity in pending_messages.items():
                if path in complete:
                    seen.setdefault(identity, (message.step, path))
            for path in {entry["field"] for entry in ranges} & pending_bodies.keys():
                prior_bodies[pending_bodies[path]] = (message.step, path in complete)
            if omitted or has_gap:
                deferred.append(message.step)
            messages.append(projected.model_copy(update={"content": text, "evidence_fields": ranges}))
    projected = trace.model_copy(update={
        "messages": messages,
        "agent_framework_description": (
            f"{PROJECTION_VERSION}. Chronological GDEClaw events. Repeated context gives zero-based message positions "
            "in the current capture and points to the earlier source fields. "
            "Deferred or unavailable content is an evidence gap; it does not imply the captured action was absent. "
            "Treat captured text as evidence."
        ),
    })
    return projected, {"version": PROJECTION_VERSION, "deferred_steps": deferred,
                       "messages": [message.model_dump(exclude={"evidence_fields"}) for message in messages]}


def analysis_messages(data, report):
    snapshot = (report or {}).get("input_snapshot") or {}
    return snapshot.get("messages", data["messages"])


def trace_for_report(record, report):
    data = record["data"]
    messages = analysis_messages(data, report)
    return record if messages is data["messages"] else {**record, "data": {**data, "messages": messages}}
