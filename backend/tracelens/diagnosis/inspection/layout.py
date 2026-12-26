"""Identify evidence by its source field and enclosing call, not by task vocabulary."""

import json
import re

from tracelens.trajectories.diagnostic_content import content_text, decoded, model_choice, obj, payload, text
from tracelens.trajectories.execution_model import execution_trace
from tracelens.trajectories.execution_view import recorded_issue
from tracelens.trajectories.protocols.deepagent import chat_message, execution_payload, present_value
from tracelens.trajectories.quality_delivery import AGENT_KINDS, TOOL_REQUESTS, model_kind, tool_kind
from tracelens.trajectories.registry import diagnosis_sources


# Only the DeepAgent adapter emits these section boundaries. A quoted delimiter
# inside input must not promote the input to the current model's answer.
SECTION = re.compile(r"\n\n\[(Input|Output|Span status code|Finish reason|Error|Attributes)\]\n")
ARGUMENT_LINK = re.compile(r" · args #(\d{1,9})\[\d+\]$")
CONTEXT = {"history", "system", "request", "auxiliary", "observation"}
NON_ACTION_REGIONS = {"system", "request", "input", "reasoning", "tool_context"}
SNAPSHOT_FIELDS = {"input", "gen_ai.input.messages"}


def layer(call):
    """Label the observed operation, never infer delivery from a successful transport."""
    kind = str(call["kind"]).upper()
    if model_kind(call):
        return "generation"
    if kind in {"GATEWAY", "LLM_GATEWAY", "TOOL_GATEWAY", "TOOL_GATEWAE", "TRANSPORT"}:
        return "transport"
    if tool_kind(call):
        return "tool"
    if kind in AGENT_KINDS or kind == "STEP":
        return "agent"
    if kind in {"DELIVERY", "DISPATCH", "MESSAGE_DELIVERY", "SEND_MESSAGE"}:
        return "dispatch"
    if kind in {"API", "CONTROL", "FLOW", "RPC", "CHAIN", "WORKFLOW", "INVOKE_WORKFLOW"}:
        return "outer"
    if kind in {"POLICY_CHECK", "RISK_CHECK", "APPROVAL", "GUARDRAIL"}:
        return "policy"
    return None


def has_action(row):
    return (row["role"] in {"assistant", "tool"} and not row.get("context_only")
            and bool(row["content"].strip() or row.get("tail", "").strip()))


def input_roles(body, row, call):
    """Locate only native role-bearing fields, never role labels supplied inside prose."""
    left, right = row["input_start"], row["input_end"]
    if row.get("context_only"):
        return []
    if call["kind"] == "AGENT":
        return [] if row.get("child_call") else [(left, right, "request")]
    incoming = obj(call.get("input")).get("messages")
    if not isinstance(incoming, list):
        return []
    user = next((m for m in reversed(incoming) if isinstance(m, dict) and m.get("role") == "user"), None)
    result = []
    for item in incoming:
        if not isinstance(item, dict):
            continue
        if item.get("role") in ("system", "developer"):
            region = "system"
        elif item is user and not row.get("child_call"):
            region = "request"
        elif (item.get("role") == "tool" and isinstance(item.get("tool_call_id"), str)
              and re.fullmatch(r"[\w.:-]{1,128}", item["tool_call_id"]) and not row.get("child_call")
              and isinstance(item.get("content"), str) and item["content"].strip()):
            # An echoed tool return is context. It cannot become a second
            # execution receipt just because another generation consumed it.
            region = "tool_context"
        else:
            continue
        message = chat_message(payload(item))
        if not message:
            continue
        role, text, name = message
        label = f"{role} ({name})" if name else role
        chunk = f"{label}: {text}"
        start = body.find(chunk, left, right)
        # A changed-context delta can omit the original block. Do not assign
        # an ambiguous occurrence or parse nested role markers in user text.
        if start >= 0 and body.rfind(chunk, left, right) == start:
            result.append((start, start + len(chunk), region))
    return result


def span_sections(body, row, call):
    first = SECTION.search(body)
    if not first:
        return
    marker = "\n\n[Output]\n"
    output = body.rfind(marker)
    if model_kind(call):
        header = obj(body.partition("\n")[2].partition("\n")[0])
        if header.get("scope") == "auxiliary or unscoped":
            row["context_only"] = True
        # A genuine response can itself quote the section delimiter. Anchor
        # against the rendered reply and keep trailing status/error metadata
        # out of the generated text.
        if output >= 0:
            captured = decoded(call.get("output"))
            packet = obj(captured)
            reply = chat_message(payload(model_choice(packet).get("message") or packet))
            if reply and (position := body.rfind(marker + reply[1])) >= 0:
                output = position
                row["output_end"] = output + len(marker) + len(reply[1])
            elif not captured or body.find(marker) != output:
                output = -1
    elif row.get("layer") in {"outer", "dispatch"}:
        # Only the adapter's rendered payload can be a positive receipt.
        # In particular a marker quoted inside the input is not an output.
        response = execution_payload(payload(decoded(call.get("output"))))
        rendered = content_text(response) if present_value(response) else ""
        output = body.rfind(marker + rendered) if rendered else -1
        if output >= 0:
            row["output_end"] = output + len(marker) + len(rendered)
    if output >= 0:
        row["output_start"] = output + len(marker)
    if first[1] == "Input":
        end = next((m for m in SECTION.finditer(body, first.end()) if m[1] not in ("Input", "Output")), None)
        row.update(input_start=first.end(), input_end=output if output >= 0 else end.start() if end else len(body))
        if regions := input_roles(body, row, call):
            row["regions"] = regions


def generation_fields(body, row, call):
    """Locate prose and native tool IDs in the adapter's rendering of this reply."""
    packet = obj(call.get("output"))
    reply = obj(model_choice(packet).get("message")) or packet
    start = row.get("output_start", 0)
    content = reply.get("content")
    if (content is not None and not isinstance(content, str)) or not body.startswith(content or "", start):
        return
    end = start + len(content or "")
    if content:
        row["speech_end"] = end
    calls = reply.get("tool_calls")
    if not isinstance(calls, list) or not calls or "output_end" not in row:
        return
    calls = payload(calls)
    cursor = end + bool(content)
    if not body.startswith(text(calls), cursor, row["output_end"]):
        return
    locations = []
    for item in calls:
        cursor += 1  # Opening bracket or comma.
        rendered = text(item)
        identifier = item.get("id") if isinstance(item, dict) else None
        if isinstance(identifier, str) and re.fullmatch(r"[\w.:-]{1,128}", identifier):
            marker = f'"id":"{identifier}"'
            if rendered.count(marker) == 1:
                left = cursor + rendered.index(marker) + len('"id":"')
                locations.append((left, left + len(identifier)))
        cursor += len(rendered)
    if locations:
        row["call_locations"] = locations


def tool_request(call):
    if str(call.get("finish_reason")).lower().replace("-", "_") in TOOL_REQUESTS:
        return True
    if not model_kind(call):
        return False
    output = call.get("output")
    if isinstance(output, list):
        output = output[0] if len(output) == 1 else None
    packet = obj(output)
    message = obj(model_choice(packet).get("message")) or packet
    if message.get("tool_calls") or message.get("function_call"):
        return True
    parts = message.get("parts") or message.get("content")
    return isinstance(parts, list) and any(
        isinstance(p, dict) and isinstance(p.get("type"), str) and p["type"] in TOOL_REQUESTS for p in parts
    )


def block_regions(message, field):
    """Identify only unambiguous, literal block payloads in a structured event."""
    start, end = field["start"], field["end"]
    body = message.content[start:end]
    blocks = obj(body).get("content")
    if not isinstance(blocks, list):
        return
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind not in ("thinking", "text") or not isinstance(text := block.get(kind), str) or not text:
            continue
        literal = json.dumps(text, ensure_ascii=False)
        offset = body.find(literal)
        if offset < 0 or body.rfind(literal) != offset:
            continue
        yield start + offset + 1, start + offset + len(literal) - 1, "reasoning" if kind == "thinking" else "output"


def event_regions(message, row, native):
    """Use the adapter's original field boundaries, including separated excerpts."""
    fields = message.evidence_fields
    regions = {}
    blocks = []
    current = None
    for field in fields:
        path = field["field"]
        name = path.rsplit("/", 1)[-1]
        if native == "message.observed" and name == "message" and message.role == "assistant":
            blocks.extend(block_regions(message, field))
        elif native.startswith("tool."):
            if name in {"input", "arguments"}:
                regions[path] = "arguments"
            elif name in {"response", "result", "output", "execution"}:
                regions[path] = "receipt"
        elif native in {"model.call.started", "trace.started"} and not field.get("source_start"):
            if name in {"system", "system_instructions"}:
                regions[path] = "system"
            elif "/messages/" in path or "/input/" in path:
                role = obj(message.content[field["start"]:field["end"]]).get("role")
                regions[path] = "system" if role in ("system", "developer") else "input"
                if role == "user" and not row.get("child_call"):
                    current = path
            elif native == "trace.started" and name in {"input", "goal"}:
                regions[path] = "request" if not row.get("child_call") else "input"
    if current:
        regions[current] = "request"
    return blocks + [(f["start"], f["end"], regions[f["field"]]) for f in fields if f["field"] in regions]


def classify(message, row, call, field, native):
    role = message.role
    event = row.get("event_type")
    if role == "system":
        return "system"
    if role == "user":
        return "request"
    if event in {"model_input", "human_feedback"} or field in SNAPSHOT_FIELDS:
        return "history"
    if role == "assistant" and message.judgable is False:
        return "history"
    if row.get("context_only"):
        return "auxiliary"
    if native == "trace.started":
        return "request" if message.evidence_fields else "observation"
    if native == "trace.completed":
        if call and recorded_issue(call):
            return "error"
        if any(f["field"] in {"/data/output", "/data/response", "/data/result", "/data/structured_output"}
               for f in message.evidence_fields):
            return "child" if row.get("child_call") else "output"
        return "observation"
    if event == "tool_request":
        return "action"
    if event == "error" or (call and (call.get("deepagent_error") or str(call["status_code"]) == "2"
                                      or str(call.get("finish_reason")).lower() in {"aborted", "cancelled", "canceled"}
                                      or recorded_issue(call))):
        return "error"
    if event == "tool_response" or row.get("layer") == "tool":
        return "receipt"
    if row.get("layer") in {"outer", "dispatch"} and "output_end" in row:
        return "receipt"
    if row.get("layer") == "dispatch":
        return "receipt" if present_value(decoded(call.get("output"))) else "action"
    if role == "assistant":
        if call and tool_request(call):
            return "action"
        return "child" if row.get("child_call") else "output"
    if call and model_kind(call):
        return "auxiliary"
    if native == "file_changes.summary":
        return "receipt"
    if event in {"observation", "agent_step"} or message.judgable is False:
        return "observation"
    if not call:
        # Portable transcripts can carry a structured execution receipt without a span.
        signal = obj(message.content[:2048].partition("\n")[0])
        if (str(signal.get("status")).lower() in {"error", "failed", "timeout"}
                or signal.get("success") is False or signal.get("isError") is True
                or (type(signal.get("exit_code")) is int and signal["exit_code"] != 0)):
            return "error"
    return "receipt"


def step_layout(trace):
    """Join only model-safe facts. Never put raw call input, output or attributes on a row."""
    sources = diagnosis_sources(trace)
    view = execution_trace(trace, hydrate=False).as_view()
    edges, first, calls, children, owners = {}, {}, {}, set(), set()
    last_user = {}
    for edge in view["message_sources"]:
        if edge["primary"]:
            edges[edge["step"]] = edge
            first.setdefault(edge["span_id"], edge["step"])
            if edge["field"] in SNAPSHOT_FIELDS and trace.messages[edge["step"]].role == "user":
                last_user[edge["span_id"]] = max(last_user.get(edge["span_id"], -1), edge["step"])
    for call in view["calls"]:
        span, parent = call["span_id"], call["parent_id"]
        calls[span] = call
        agent = str(call["kind"]).upper() in AGENT_KINDS
        if agent or parent in owners:
            owners.add(span)
        if call.get("subagent") or parent in children or (agent and parent in owners):
            children.add(span)

    rows = []
    final = None
    for message in trace.messages:
        step = message.step
        source = sources.get(step)
        edge = edges.get(step, {})
        span = (source and source.span_id) or edge.get("span_id")
        call = calls.get(span)
        row = {"step": step, "role": message.role}
        if message.name:
            row["name"] = message.name[:100]
        if source:
            for key in ("span_kind", "event_type", "parent_step"):
                if (value := getattr(source, key)) is not None:
                    row[key] = value
        if call:
            row.setdefault("span_kind", str(call["kind"])[:100])
            if operation := layer(call):
                row["layer"] = operation
            for key in ("start_offset_us", "end_offset_us"):
                if call.get(key) is not None:
                    row[key] = call[key]
            parent = first.get(call["parent_id"])
            if parent is not None and parent != step:
                row.setdefault("parent_step", parent)
            if span in children:
                row["child_call"] = True
            if tool_kind(call) and first.get(span, step) < step:
                row["request_step"] = first[span]
            if trace.deepagent and row.get("layer") in {"generation", "agent", "dispatch", "outer"}:
                span_sections(message.content, row, call)
        native = source.metadata.get("gdeclaw_type") if source else None
        if native and (regions := event_regions(message, row, native)):
            row["regions"] = regions
        # The adapter can elide identical arguments on a queued tool call.
        # Resolve only its generated header, never references in field bodies.
        if native and native.startswith("tool.") and row.get("event_type") == "tool_request":
            header = message.content.partition("\n")[0]
            if link := ARGUMENT_LINK.search(header):
                prior = int(link[1])
                if prior < step and rows[prior].get("event_type") == "model_output":
                    row["arguments_step"] = prior
        kind = classify(message, row, call, edge.get("field"), native)
        if kind in {"action", "output"} and row.get("layer") == "generation" and message.role == "assistant":
            generation_fields(message.content, row, call)
        if kind == "request" and step < last_user.get(span, -1):
            kind = "history"
        if kind in CONTEXT:
            row["context_only"] = True
        if kind in {"request", "action"} and not row.get("child_call") and row.get("layer") != "dispatch":
            final = None
        if kind in {"receipt", "error"} and not call and final is not None:
            # In a transcript with no call metadata, an assistant message before
            # a tool result is not evidence of a terminal response.
            final = None
        if kind == "output" and not row.get("child_call") and message.content.strip():
            final = step
        row["evidence_kind"] = kind
        rows.append(row)
    if final is not None:
        rows[final]["evidence_kind"] = "final_candidate"
    return rows
