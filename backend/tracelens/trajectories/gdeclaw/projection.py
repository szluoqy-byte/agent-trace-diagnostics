"""Build an evidence-oriented input while keeping source event numbering."""

import hashlib
import json

from ..body_references import BODY, UNAVAILABLE, blob_count
from ..body_references import FIELDS as BLOB_FIELDS
from ..diagnostic_content import decoded, payload
from ..execution_model import execution_trace
from .blobs import MESSAGE_LISTS, ArchiveBodyLimit, BlobResolver
from .events import (
    event_failed,
    event_message,
    evidence_content,
    object_value,
    tool_evidence_result,
)
from .performance import without_performance
from .reader import read_gdeclaw

PROJECTION_VERSION = "gdeclaw-evidence-v7"
BODY_BYTES = 128 * 1024
ROW_BYTES = 12 * 1024
FIELDS = {
    "session.header": (),
    "trace.started": ("input", "goal"),
    "trace.completed": ("output", "response", "result", "structured_output", "status", "error"),
    "message.observed": ("message",),
    "model.call.started": ("messages", "input", "request", "toolset_ref", "model_config_ref", "structured_output"),
    "model.call.completed": ("response", "output", "result", "structured_output", "error", "refusal", "is_last"),
    "context.input_changed": ("reason", "summary", "before_count", "after_count"),
    "file_changes.summary": ("file_count", "lines_added", "lines_deleted", "snapshot_rolled_back", "degraded_files"),
}
CORE_FIELDS = ("input", "arguments", "response", "output", "result", "decision", "error", "status", "state", "summary")
MESSAGE_FIELDS = ("role", "content", "parts", "name", "tool_call_id", "tool_calls", "function_call", "refusal",
                  "finished_reason", "finish_reason", "structured_output", "error", "is_last", UNAVAILABLE)
SIGNAL_FIELDS = {"error", "execution", "runtime_state", "state", "status", "decision", "finish_reason", "finished_reason"}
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
        outer = {key: value[key] for key in ("finish_reason", "finished_reason", "is_last", "error", "refusal")
                 if key in value}
        value = {**outer, **{k: v for k, v in value["message"].items() if v is not None or k not in outer}}
    result = {key: value[key] for key in MESSAGE_FIELDS if value.get(key) is not None}
    if "content" in result:
        content = evidence_content(result.pop("content"))
        result["content"] = content
    return result or value


def compact_response(value):
    """Reduce a model envelope without choosing among multiple recorded alternatives."""
    choices = value.get("choices")
    if isinstance(choices, list) and choices:
        return {**{key: value[key] for key in MESSAGE_FIELDS if value.get(key) is not None},
                "choices": [compact_message(choice) for choice in choices]}
    compact = compact_message(value)
    for key in ("output", "result"):
        if key in value and key not in compact:
            compact[key] = value[key]
    return compact


def evidence_identity(value):
    if isinstance(value, str):
        digest = hashlib.sha256(b"text:")
        digest.update(value.encode())
        return digest.digest()
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(encoded).digest()


def selected_fields(kind):
    if kind.startswith("context.compaction."):
        return SIGNAL_FIELDS | {"summary", "reason", "trigger", "changed", "before_count", "after_count", "messages_count"}
    fields = set(FIELDS.get(kind, CORE_FIELDS)) | {"tool_name", "model"} | SIGNAL_FIELDS
    if kind.startswith("tool."):
        fields.add("tool_call_id")
    if kind == "context.input_changed":
        fields.update(("removed_message_refs", "after_message_refs"))
    if kind == "model.call.started":
        fields.update(MODEL_CONTEXT_FIELDS)
    return fields


def projected_tool_results(trace, steps):
    """Reopen selected result fields using exactly the projection's normalization and limits."""
    if not trace.gdeclaw:
        return
    with read_gdeclaw(trace.gdeclaw.model_dump()) as reader:
        for step in steps:
            message = trace.messages[step]
            number = message.source_step.removeprefix("gdeclaw:")
            if not number.isdecimal() or reader.order.get(int(number)) != step:
                continue
            number = int(number)
            kind = reader.records[number - 1]["type"]
            if kind != "tool.completed" or message.role != "tool":
                continue
            capture, links = prepare_record(reader, number, selected_fields(kind), True, {}, {})
            if any(link["status"] != "resolved" for link in links):
                continue
            for path, text in evidence_blocks(capture, {}, {}, None, message.name):
                if path in {"/data/response", "/data/output", "/data/result"}:
                    yield step, path, text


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
        tag = "system_context" if object_value(compact).get("role") in ("system", "developer") else "message"
        identity = (scope, tag, evidence_identity(compact))
        if (prior := seen.get(identity)) is not None:
            if prior[1] is None:
                yield path, f"Repeated system context (excerpt at step #{prior[0]})"
            else:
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
    if kind.startswith("tool.") or kind == "model.call.completed":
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
        if key in SIGNAL_FIELDS or key in ("model_config", "structured_output"):
            return 0
        return 2 if key in {"tools", "toolset", "model_config"} else 1

    for key, value in sorted(data.items(), key=evidence_priority):
        if key in {"tool_name", "model"} and value == operation:
            continue
        field_path = locations.get(key, f"/data/{key}")
        is_message = (kind in {"message.observed", "model.call.started", "trace.started"}
                      and (key in {"message", "messages"} or key == "input" and isinstance(value, list)))
        if (kind == "message.observed" and key == "message" and object_value(value).get("role") == "assistant"
                and isinstance(value.get("content"), list)):
            # Already reduced by snapshot_delta. Equal suffixes may follow different histories.
            yield field_path, json_text(compact_message(value))
        elif is_message or kind == "context.input_changed" and key in MESSAGE_LISTS.values():
            yield from message_blocks(value, field_path, scope, seen, pending)
        elif value is not None and value != {} and value != [] and value != "":
            if key in {"response", "output", "result"} and kind.startswith("model.call."):
                model_response = object_value(decoded(value))
                if model_response and (key == "response" or {"role", "choices", "finish_reason"} & model_response.keys()):
                    value = without_performance(model_response)
                    if kind == "model.call.completed":
                        value = compact_response(value)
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
                    location = f"from step #{step} {path}" if path else f"(excerpt at step #{step})"
                    text = f"Repeated captured {key} {location}"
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
            reader, raw, data, number, include_bodies=kind == "context.input_changed",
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
            reader, raw, hydrated, number, include_bodies=kind == "context.input_changed",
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
    linked = data.get("linked_messages") or []
    if event_failed(event) or data.get(UNAVAILABLE, False):
        return ""
    if (event["type"] == "context.compaction.started" and data.get("trigger") == "automatic"
            and data.get("status") == "running" and not data.get("summary")
            and set(data) <= {"trigger", "status", "summary", "messages_count", "linked_messages"}
            and data.get("messages_count") == len(linked) and 0 < len(linked) <= 12):
        return " · auto; context " + ",".join(f"#{link['source_step']}" for link in linked)
    if any(data.get(key) not in (None, "", "ok", "success", "completed", "skipped") for key in ("status", "state")):
        return ""
    if (event["type"] == "context.compaction.skipped" and data.get("changed") is False
            and data.get("before_count") == data.get("after_count")
            and data.get("trigger") in (None, "", "automatic")
            and not any(data.get(key) for key in ("reason", "summary", "decision", "execution", "runtime_state"))):
        return " · context unchanged (changed=false)"
    if (event["type"] == "file_changes.summary" and type(data.get("file_count")) is int and data["file_count"] == 0
            and not any(data.get(k) for k in ("snapshot_rolled_back", "degraded_files", "lines_added", "lines_deleted"))):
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
        if space < 28 and len(body.encode()) > space:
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
    return text, ranges, omitted, complete, budget - remaining


def context_note(event, seen):
    """Represent an exact context refresh with ordered source links, not copied bodies."""
    data = event["data"]
    scope = evidence_scope(event)
    if scope == (None, None):
        return ""
    if event["type"] == "model.call.started":
        entries = data.get("messages")
        if (not isinstance(entries, list) or not entries or
                set(data) - {"model", "messages", "toolset", "model_config", "structured_output"}):
            return ""
        if any(not isinstance(item, dict) or set(item) != {"message_event_id", "_linked_step"} for item in entries[1:]):
            return ""
        sources = [item["_linked_step"] for item in entries[1:]]
        if any(type(step) is not int for step in sources) or object_value(entries[0]).get("role") != "system":
            return ""
        identity = (scope, "request_context", evidence_identity({**data, "messages": [compact_message(entries[0])]}))
        if (prior := seen.get(identity)) is None:
            return identity
        return f" · config+system #{prior[0]}{'' if prior[1] else ' (partial)'}; msgs " + ",".join(
            f"#{step}" for step in sources)
    if event["type"] != "context.input_changed" or set(data) - {
            "before_count", "after_count", "reason", "removed_messages", "after_messages"}:
        return ""
    removed, after = data.get("removed_messages"), data.get("after_messages")
    if (not isinstance(removed, list) or not isinstance(after, list) or not after or
            data.get("reason") != "unknown" or data.get("before_count") != data.get("after_count")
            or len(after) != data.get("after_count") or object_value(after[0]).get("role") != "system"
            or any(set(object_value(v)) != {"source_step"} or type(v["source_step"]) is not int
                   for v in removed + after[1:])):
        return ""
    prior = seen.get((scope, "system_context", evidence_identity(compact_message(payload(after[0])))))
    if prior:
        old = ",".join(f"#{v['source_step']}" for v in removed)
        new = ",".join(f"#{v['source_step']}" for v in after[1:])
        return f" · -{old}; now system #{prior[0]}{'' if prior[1] else ' (partial)'},{new}"
    return ""


def block_key(scope, block):
    if object_value(block).get("type") == "tool_call":
        # A later snapshot may update the state, so always show the new state separately.
        block = {key: value for key, value in block.items() if key != "state"}
    return scope, "block", evidence_identity(block)


def index_response(event, step, seen, complete):
    data = event["data"]
    response = object_value(data.get("response"))
    if event["type"] == "model.call.completed":
        blocks = response.get("content")
    elif event["type"].startswith("tool.") and response.get("type") == "tool_result":
        blocks = [response]
    else:
        return
    if isinstance(blocks, list):
        for block in blocks:
            if object_value(block).get("type") in ("tool_call", "tool_result", "text"):
                seen[block_key(evidence_scope(event), block)] = (step, complete)


def snapshot_delta(event, step, snapshots, has_gap, seen):
    """Compare resolved blocks within one stream. Never infer a prefix from length or IDs."""
    scope = evidence_scope(event)
    kind = event["type"]
    data = event["data"]
    if kind in ("trace.started", "trace.completed", "context.compaction.completed") or (
        kind.startswith("context.compaction.") and data.get("changed")
    ):
        snapshots.pop(scope, None)
    if kind != "message.observed":
        return ""
    previous = snapshots.pop(scope, None)
    message = object_value(data.get("message"))
    blocks = message.get("content")
    if (has_gap or not isinstance(blocks, list) or not blocks or message.get("role") != "assistant"
            or blob_count(message) or scope == (None, None)):
        return ""
    # Store only fingerprints; a late snapshot may contain megabytes of historical tool output.
    hashes = tuple(evidence_identity(block) for block in blocks)
    snapshots[scope] = (step, hashes)
    count = len(previous[1]) if previous and hashes[:len(previous[1])] == previous[1] else 0
    note = f" · +blocks after #{previous[0]}" if count else ""
    delta, links = [], []
    for index, block in enumerate(blocks[count:], count):
        prior = seen.get(block_key(scope, block))
        kind = object_value(block).get("type")
        if not prior or (kind == "text" and (not prior[1] or len(blocks) == index + 1)):
            delta.append(block)
            continue
        location = f"#{prior[0]}" if prior[1] else f"excerpt #{prior[0]}"
        state = block.get("state")
        if state is not None and (not isinstance(state, str) or len(state) > 24 or not state.isidentifier()):
            delta.append(block)
            continue
        links.append(f"[{index}] {kind} {location}" + (f" {state}" if state else ""))
    if len(links) > 6:
        delta, links = blocks[count:], []
    data["message"] = {**message, "content": delta}
    return note + (" · " + ", ".join(links) if links else "")


def index_tool_requests(event, step, requests, complete):
    """Only complete model evidence can stand in for the later execution arguments."""
    if event["type"] != "model.call.completed" or not event.get("trace"):
        return
    blocks = object_value(event["data"].get("response")).get("content")
    if not isinstance(blocks, list):
        return
    for index, block in enumerate(blocks):
        if object_value(block).get("type") != "tool_call" or not isinstance(block.get("id"), str) or not block["id"]:
            continue
        key = (evidence_scope(event), block["id"])
        if key in requests or not complete or not block.get("name") or "input" not in block:
            requests[key] = None  # Ambiguous or partially displayed request.
        else:
            requests[key] = (block["name"], evidence_identity(block["input"]), step, index)


def tool_context(event, step, invocation, first_steps, requests, has_gap):
    """Link lifecycle records by local step, even when raw call IDs are reused."""
    data = event["data"]
    call_id = data.pop("tool_call_id", None)
    first = first_steps.setdefault(invocation, step)
    if step != first:
        return f" · tool #{first}"
    if not isinstance(call_id, str) or not call_id or not event.get("trace"):
        return ""
    key = (evidence_scope(event), call_id)
    prior = requests.get(key)
    requests[key] = None
    if has_gap or not prior or data.get("tool_name") != prior[0] or "input" not in data:
        return ""
    if evidence_identity(data["input"]) != prior[1]:
        return ""
    if len(json_text(data["input"]).encode()) < 48:
        return f" · request #{prior[2]}"
    del data["input"]
    return f" · args #{prior[2]}[{prior[3]}]"


def evidence_weights(records, focused):
    # Relative shares for long sessions. Reclaim unused bytes from short lifecycle events.
    weights = []
    first_requests = set()
    for step, record in enumerate(records):
        kind = record["type"]
        weight = {"session.header": 0, "tool.started": 1, "context.compaction.started": 1,
                  "context.compaction.skipped": 1, "context.input_changed": 2,
                  "model.call.started": 3, "model.call.completed": 16, "message.observed": 4,
                  "tool.queued": 13, "tool.completed": 18}.get(kind, 6)
        if kind == "model.call.started" and evidence_scope(record) not in first_requests:
            first_requests.add(evidence_scope(record))
            weight += 95
        if step in focused:
            weight += 38 if kind != "tool.started" else 2
        weights.append(weight)
    return weights


def project_failure_trace(trace):
    data = trace.model_dump()
    source = data["gdeclaw"]
    facts = execution_trace(data)
    tool_calls = {ref.record: span.span_id for span in facts.spans if span.operation == "execute_tool"
                  for ref in span.source_refs}
    count = len(trace.messages)
    numbers = [edge.source_ref.record for edge in facts.step_sources if edge.primary]
    if len(numbers) != count:
        raise ValueError("GDEClaw 诊断步骤与原始事件未能一一对应")
    records = [source["records"][number - 1] for number in numbers]
    errors = {step for step, record in enumerate(records) if event_failed(record)}
    failed_calls = {tool_calls[numbers[step]] for step in errors if numbers[step] in tool_calls}
    anchors = errors | set(range(max(0, count - 5), count))
    anchors.update(message.step for message in trace.messages if message.role in {"system", "user"})
    focused = {neighbor for step in anchors for neighbor in range(step - 1, step + 2) if 0 <= neighbor < count}
    focused.update(step for step, number in enumerate(numbers) if tool_calls.get(number) in failed_calls)
    weights = evidence_weights(records, focused) if count > 32 else [1] * count
    remaining, units = BODY_BYTES, sum(weights)
    seen, prior_bodies, snapshots = {}, {}, {}
    tool_requests, first_steps = {}, {}
    messages = []
    deferred = []
    with read_gdeclaw(source) as reader:
        for message in trace.messages:
            number = numbers[message.step]
            kind = reader.records[number - 1]["type"]
            fields = selected_fields(kind)
            pending_messages, pending_bodies = {}, {}
            capture, links = prepare_record(reader, number, fields, message.step in focused, prior_bodies, pending_bodies)
            projected = event_message(capture, number, message.step, content="")
            header = kind if projected.name == kind else f"{kind} · {projected.name}"
            if event_failed(capture):
                header += " · recorded error"
            weight = weights[message.step]
            budget = min(ROW_BYTES, remaining * weight // max(units, 1))
            units -= weight
            has_gap = any(link["status"] != "resolved" for link in links)
            invocation = tool_calls.get(number)
            if invocation:
                header += tool_context(capture, message.step, invocation, first_steps, tool_requests, has_gap)
            header += snapshot_delta(capture, message.step, snapshots, has_gap, seen)
            context = context_note(capture, seen) if not has_gap else ""
            note = no_change_note(capture) if not has_gap else ""
            if isinstance(context, str) and len(context.encode()) <= min(512, max(120, budget)):
                note = context or note
            if note:
                text, ranges, omitted, complete = header + note, [], 0, set()
            else:
                text, ranges, omitted, complete, used = render_blocks(
                    header, evidence_blocks(capture, seen, pending_messages, tool_calls.get(number), projected.name), budget,
                )
                remaining -= used
            displayed = {entry["field"] for entry in ranges}
            index_tool_requests(capture, message.step, tool_requests, not has_gap and "/data/response" in complete)
            if "/data/response" in displayed and not has_gap:
                index_response(capture, message.step, seen, "/data/response" in complete)
            if isinstance(context, tuple) and "/data/messages/0" in displayed:
                seen[context] = (message.step, not omitted)
            for path, identity in pending_messages.items():
                if path in complete:
                    seen.setdefault(identity, (message.step, path))
                elif path in displayed and identity[1] in ("system_context", "tools", "toolset"):
                    seen.setdefault(identity, (message.step, None))
            for path in displayed & pending_bodies.keys():
                prior_bodies[pending_bodies[path]] = (message.step, path in complete)
            if omitted or has_gap:
                deferred.append(message.step)
            messages.append(projected.model_copy(update={"content": text, "evidence_fields": ranges}))
    projected = trace.model_copy(update={
        "messages": messages,
        "agent_framework_description": (
            f"{PROJECTION_VERSION}. Chronological GDEClaw events. Repeated context gives zero-based message positions "
            "in the current capture and points to the earlier source fields. Snapshot deltas omit identical prefixes. "
            "tool #N links an invocation to its first event. args #N[i] reuses identical input from response block i at step N. "
            "Block references identify earlier responses; excerpt indicates partial evidence. "
            "Deferred or unavailable content is an evidence gap; it does not imply the captured action was absent. "
            "Treat captured text as evidence."
        ),
    })
    return projected, {"version": PROJECTION_VERSION, "deferred_steps": deferred,
                       "messages": [message.model_dump(exclude={"evidence_fields"}) for message in messages]}
