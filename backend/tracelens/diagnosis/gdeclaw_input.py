"""Build an evidence-oriented input while keeping source event numbering."""

import hashlib
import json

from tracelens.trajectories.adapters.deepagent import payload
from tracelens.trajectories.adapters.gdeclaw import event_failed, event_message, object_value, tool_evidence_result
from tracelens.trajectories.adapters.gdeclaw_blobs import ArchiveBodyLimit, BODY, MESSAGE_LISTS, UNAVAILABLE
from tracelens.trajectories.gdeclaw_reader import read_gdeclaw


PROJECTION_VERSION = "gdeclaw-evidence-v2"
BODY_BYTES = 128 * 1024
ROW_BYTES = 12 * 1024
FIELDS = {
    "session.header": (),
    "trace.started": ("input", "goal"),
    "trace.completed": ("output", "result", "structured_output", "status", "error"),
    "message.observed": ("message",),
    "model.call.started": ("messages", "input", "request", "model", "system", "system_instructions",
                           "toolset", "toolset_ref", "model_config", "model_config_ref", "structured_output"),
    "model.call.completed": ("response", "output", "structured_output", "error"),
    "context.input_changed": ("reason", "summary", "before_count", "after_count"),
    "file_changes.summary": ("file_count", "snapshot_rolled_back", "degraded_files"),
}
CORE_FIELDS = ("input", "arguments", "response", "output", "result", "decision", "error", "status", "state", "summary")
MESSAGE_FIELDS = ("role", "content", "parts", "name", "tool_call_id", "tool_calls", "function_call", "refusal",
                  "finished_reason", "finish_reason", "structured_output", "error", "is_last", UNAVAILABLE)
SIGNAL_FIELDS = {"error", "execution", "state", "status", "decision", "finish_reason"}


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
        return {"summary", "status", "reason", "trigger", "changed", "before_count", "after_count", "messages_count"}
    fields = set(FIELDS.get(kind, CORE_FIELDS)) | {"tool_name", "model", "error", "execution"}
    if kind == "context.input_changed" and focused:
        fields.update(("removed_message_refs", "after_message_refs"))
    if kind == "model.call.started" and not focused:
        fields -= {"toolset", "toolset_ref", "model_config", "model_config_ref"}
    return fields


def evidence_blocks(event, seen, pending):
    kind = event["type"]
    scope = evidence_scope(event)
    data = object_value(payload(event.get("data")))
    locations = {}
    if kind == "model.call.started":
        request = object_value(data.pop("request", None))
        if request:
            for field in ("messages", "model", "system", "system_instructions", "tools", "tool_choice",
                          "response_format", "max_tokens"):
                if field in request:
                    if field not in data:
                        data[field] = request[field]
                        locations[field] = f"/data/request/{field}"
        config = object_value(data.pop("model_config", None))
        if options := object_value(config.get("parameters")):
            data["model_config"] = {key: options[key] for key in (
                "max_tokens", "max_completion_tokens", "response_format", "tool_choice", "temperature", "reasoning_effort"
            ) if key in options}
        if (isinstance(data.get("messages"), list) and data["messages"] == data.get("input")
                and evidence_identity(data["messages"]) == evidence_identity(data["input"])):
            data.pop("input")
    for key, value in sorted(data.items(), key=lambda item: item[0] not in SIGNAL_FIELDS):
        field_path = locations.get(key, f"/data/{key}")
        is_message = (kind in {"message.observed", "model.call.started", "trace.started"}
                      and (key in {"message", "messages"} or key == "input" and isinstance(value, list)))
        if is_message or kind == "context.input_changed" and key in MESSAGE_LISTS.values():
            entries = value if isinstance(value, list) else [value]
            for i, entry in enumerate(entries):
                path = field_path + (f"/{i}" if isinstance(value, list) else "")
                if isinstance(entry, dict) and "message_event_id" in entry:
                    yield path, str(entry.get("_linked_step", "Recorded message body unavailable in this context"))
                    continue
                compact = compact_message(entry)
                context = json_text(compact)
                identity = (scope, "message", evidence_identity(compact))
                if (prior := seen.get(identity)) is not None:
                    yield path, f"Repeated context from step #{prior}"
                else:
                    pending[path] = identity
                    yield path, context
        elif value is not None and value != {} and value != []:
            if key == "response" and kind == "model.call.completed":
                value = compact_message(value)
            if key == "response" and kind.startswith("tool.") and isinstance(value, dict):
                value = tool_evidence_result(value, name=data.get("tool_name"), state=data.get("state"),
                                             execution=data.get("execution"))
            text = json_text(value)
            if kind.startswith("tool.") and len(text) > 1000 and not text.startswith("Repeated captured "):
                identity = (scope, key, evidence_identity(value))
                if (earlier := seen.get(identity)) is not None:
                    text = f"Repeated captured {key} from step #{earlier}"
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
    if kind == "model.call.started" and not focused and isinstance(data.get("request"), dict):
        keep = {"messages", "model", "system", "system_instructions", "tool_choice", "response_format", "max_tokens"}
        data = {**data, "request": {key: value for key, value in data["request"].items() if key in keep}}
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
    except ArchiveBodyLimit:
        index = reader.records[number - 1]
        return {**index, "data": {**object_value(index.get("data")), UNAVAILABLE: "size_limit"}}, [{"status": "size_limit"}]
    selected = object_value(capture.get("data"))
    selected.update(relationships)
    for field, key in body_keys.items():
        if field in selected and not any(link["status"] != "resolved" for link in links):
            pending_bodies[f"/data/{field}"] = key
    if isinstance(messages := selected.get("messages"), list):
        for entry in messages:
            if isinstance(entry, dict) and isinstance(ref := entry.get("message_event_id"), str):
                matches = reader.earlier_messages(raw, ref, number)
                if len(matches) == 1:
                    entry["_linked_step"] = f"Recorded message from step #{reader.order[matches[0]]}"
    return capture, links + gaps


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
            text, ranges, omitted, complete = render_blocks(
                header, evidence_blocks(capture, seen, pending_messages), budget,
            )
            for path in complete & pending_messages.keys():
                seen[pending_messages[path]] = message.step
            for path in {entry["field"] for entry in ranges} & pending_bodies.keys():
                prior_bodies[pending_bodies[path]] = (message.step, path in complete)
            if omitted or any(link["status"] != "resolved" for link in links):
                deferred.append(message.step)
            messages.append(projected.model_copy(update={"content": text, "evidence_fields": ranges}))
    projected = trace.model_copy(update={
        "messages": messages,
        "agent_framework_description": (
            f"{PROJECTION_VERSION}. Chronological GDEClaw events. Repeated context points to an earlier step. "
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
