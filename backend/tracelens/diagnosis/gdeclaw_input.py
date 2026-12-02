"""Build an evidence-oriented input while keeping source event numbering."""

import hashlib
import json

from tracelens.trajectories.adapters.deepagent import payload
from tracelens.trajectories.adapters.gdeclaw import event_failed, event_message, object_value
from tracelens.trajectories.adapters.gdeclaw_blobs import ArchiveBodyLimit, BODY, UNAVAILABLE
from tracelens.trajectories.gdeclaw_reader import read_gdeclaw


PROJECTION_VERSION = "gdeclaw-evidence-v1"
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
}
CORE_FIELDS = ("input", "arguments", "response", "output", "result", "decision", "error", "status", "state", "summary")
MESSAGE_FIELDS = ("role", "content", "parts", "name", "tool_call_id", "tool_calls", "function_call", "refusal",
                  "finished_reason", "finish_reason", "structured_output", "error")
SIGNAL_FIELDS = {"error", "execution", "state", "status", "decision", "finish_reason"}


def json_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def compact_message(value):
    if not isinstance(value, dict):
        return value
    if "role" not in value and isinstance(value.get("message"), dict):
        value = value["message"]
    return {key: value[key] for key in MESSAGE_FIELDS if key in value} or value


def selected_fields(kind, focused):
    if kind.startswith("context.compaction."):
        return {"summary", "status", "reason", "trigger", "before_count", "after_count", "messages_count"}
    fields = set(FIELDS.get(kind, CORE_FIELDS)) | {"tool_name", "model", "error", "execution"}
    if kind == "context.input_changed" and focused:
        fields.update(("removed_message_refs", "after_message_refs"))
    if kind == "model.call.started" and not focused:
        fields -= {"toolset", "toolset_ref", "model_config", "model_config_ref"}
    return fields


def evidence_blocks(event, step, seen):
    kind = event["type"]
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
    for key, value in sorted(data.items(), key=lambda item: item[0] not in SIGNAL_FIELDS):
        field_path = locations.get(key, f"/data/{key}")
        if key in {"message", "messages", "input"} and (kind in {"message.observed", "model.call.started", "trace.started"}
                                                        and (key != "input" or isinstance(value, list))):
            entries = value if isinstance(value, list) else [value]
            for i, entry in enumerate(entries):
                path = field_path + (f"/{i}" if isinstance(value, list) else "")
                if isinstance(entry, dict) and "message_event_id" in entry:
                    yield path, str(entry.get("_linked_step", "Recorded message body unavailable in this context"))
                    continue
                context = json_text(compact_message(entry))
                identity = hashlib.sha256(context.encode()).digest()
                prior = seen.setdefault(("message", identity), step)
                yield path, context if prior == step else f"Repeated context from step #{prior}"
        elif value is not None and value != {} and value != []:
            if key == "response" and kind == "model.call.completed":
                value = compact_message(value)
            if key == "response" and kind.startswith("tool.") and isinstance(value, dict):
                # Tool wrappers can repeat the delivered text verbatim in source metadata.
                value = {field: body for field, body in value.items() if field != "metadata"} or value
            text = json_text(value)
            if kind.startswith("tool.") and len(text) > 1000:
                identity = hashlib.sha256(text.encode()).digest()
                earlier = seen.setdefault((key, identity), step)
                if earlier != step:
                    text = f"Repeated captured {key} from step #{earlier}"
            yield field_path, text


def prepare_record(reader, number, fields, focused, prior_bodies):
    raw = reader.raw(number)
    kind = raw["type"]
    data = object_value(raw.get("data"))
    if kind == "model.call.started" and not focused and isinstance(data.get("request"), dict):
        keep = {"messages", "model", "system", "system_instructions", "tool_choice", "response_format", "max_tokens"}
        data = {**data, "request": {key: value for key, value in data["request"].items() if key in keep}}
    body_keys = {}
    if kind.startswith("tool.") and not focused:
        data = data.copy()
        for field in ("input", "response", "output"):
            item = object_value(data.get(field))
            if item.keys() == {BODY}:
                key = (field, json_text(item[BODY]))
                if key in prior_bodies:
                    data[field] = f"Repeated captured {field} from step #{prior_bodies[key]}"
                else:
                    body_keys[field] = key
    try:
        capture, links = reader.event(number, fields, follow_messages=kind == "context.input_changed" and focused,
                                      record={**raw, "data": data})
    except ArchiveBodyLimit:
        index = reader.records[number - 1]
        return {**index, "data": {**object_value(index.get("data")), UNAVAILABLE: "size_limit"}}, [{"status": "size_limit"}]
    selected = object_value(capture.get("data"))
    for field, key in body_keys.items():
        if field in selected and not any(link["status"] != "resolved" for link in links):
            prior_bodies[key] = reader.order[number]
    if kind.startswith("context.") or kind == "trace.completed":
        if isinstance(values := data.get("messages"), list):
            steps = [reader.order[matches[0]] for entry in values
                     if isinstance(ref := object_value(entry).get("message_event_id"), str)
                     and len(matches := reader.earlier_messages(raw, ref, number)) == 1]
            if steps:
                selected["linked_message_steps"] = steps
        for field in ("removed_message_refs", "after_message_refs"):
            if isinstance(values := data.get(field), list):
                steps = [reader.order[matches[0]] for ref in values if isinstance(ref, str)
                         and len(matches := reader.earlier_messages(raw, ref, number)) == 1]
                selected[f"{field.removesuffix('_refs')}_steps"] = {"steps": steps, "recorded_count": len(values)}
    if isinstance(messages := selected.get("messages"), list):
        for entry in messages:
            if isinstance(entry, dict) and isinstance(ref := entry.get("message_event_id"), str):
                matches = reader.earlier_messages(raw, ref, number)
                if len(matches) == 1:
                    entry["_linked_step"] = f"Recorded message from step #{reader.order[matches[0]]}"
    return capture, links


def render_blocks(header, blocks, budget):
    text = header
    ranges, omitted = [], 0
    remaining = budget
    blocks = list(blocks)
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
            remaining -= len(encoded) + len(prefix.encode())
        else:
            limit = (space - 24) // 2
            head, tail = encoded[:limit].decode(errors="ignore"), encoded[-limit:].decode(errors="ignore")
            portions = ((0, head), (len(body) - len(tail), tail))
            omitted += 1
            remaining -= available
        text += prefix
        for index, (offset, part) in enumerate(portions):
            if index:
                text += "\n[… omitted …]\n"
            start = len(text)
            text += part
            if not body.startswith(("Repeated ", "Recorded message ")):
                ranges.append({"field": path, "start": start, "end": len(text), "source_start": offset})
    if omitted:
        text += f"\n[{omitted} evidence field(s) partially shown or deferred]"
    return text, ranges, omitted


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
            capture, links = prepare_record(reader, number, fields, message.step in focused, prior_bodies)
            projected = event_message(capture, number, message.step, content="")
            header = kind if projected.name == kind else f"{kind} · {projected.name}"
            if event_failed(capture):
                header += " · recorded error"
            budget = ordinary_bytes + (focus_bytes if message.step in focused else 0)
            text, ranges, omitted = render_blocks(header, evidence_blocks(capture, message.step, seen), budget)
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
