"""Identify verifiable delivery within the final root Agent turn."""

from collections import defaultdict
from dataclasses import dataclass, replace
import json

from tracelens.trajectories.adapters.deepagent import call_scope, decoded, failed_finish, model_choice, obj, payload
from tracelens.trajectories.adapters.gdeclaw import blob_count
from tracelens.trajectories.adapters.gdeclaw_blobs import ArchiveBodyLimit, UNAVAILABLE
from tracelens.trajectories.adapters.otel_genai import INPUT, OUTPUT, _attributes
from tracelens.trajectories.gdeclaw_replay import stream_response


AGENT_KINDS = {"AGENT", "INVOKE_AGENT", "AGENT_TASK"}
TOOL_REQUESTS = {"tool_call", "tool_calls", "tool_use", "function_call"}
STOP_REASONS = TOOL_REQUESTS | {"length", "timeout", "cancelled", "incomplete", "max_tokens", "refusal"}
ARTIFACT_FIELDS = ("name", "filename", "path", "file_id", "artifact_id", "id", "media_type")


@dataclass
class Delivery:
    reason: str = "no_candidate"
    source: dict | None = None
    text: str = ""
    step: int | None = None


def end_time(call):
    return call["end_offset_us"] if call["end_offset_us"] is not None else -1


def tool_kind(call):
    kind = str(call["kind"]).upper()
    return kind == "EXECUTE_TOOL" or kind.startswith("TOOL")


def model_kind(call):
    return str(call["kind"]).lower() in {"llm", "chat", "text_completion", "generate_content"}


def otel_model_call(call):
    if tool_kind(call) or str(call["kind"]).upper() in AGENT_KINDS:
        return False
    attrs = _attributes(call["raw"].get("attributes", []))
    return INPUT in attrs or OUTPUT in attrs


def root_agent(calls, scopes):
    roots = (call for call in calls if str(call["kind"]).upper() in AGENT_KINDS
             and scopes[call["span_id"]] is None)
    # A newer Agent turn can start before background activity from a prior turn ends.
    return max(roots, key=lambda c: (c.get("start_order") if c.get("start_order") is not None
                                     else c["start_offset_us"] if c["start_offset_us"] is not None
                                     else end_time(c), end_time(c)), default=None)


def is_descendant(call, root_id, by_span):
    if root_id is None:
        return True
    seen = set()
    parent = call["parent_id"]
    while parent and parent not in seen:
        if parent == root_id:
            return True
        seen.add(parent)
        parent = by_span.get(parent, {}).get("parent_id")
    return False


def structured(value):
    return json.dumps(payload(value), ensure_ascii=False, separators=(",", ":"))


def content_text(content):
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        return structured(content) if content else ""
    if isinstance(content, list):
        chunks = []
        for part in content:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if not (kind is None or isinstance(kind, str)):
                continue
            if kind in {"text", "output_text", None}:
                text = part.get("text", part.get("content"))
                if isinstance(text, str):
                    chunks.append(text)
            if kind in {"file", "artifact", "output_file"}:
                metadata = obj(part.get("file") or part.get("artifact") or part)
                fields = {key: metadata[key] for key in ARTIFACT_FIELDS
                          if isinstance(metadata.get(key), str) and metadata[key].strip()}
                if any(key != "media_type" for key in fields):
                    chunks.append(structured({"type": part["type"], **fields}))
        return "\n".join(chunks).strip()
    return ""


def candidate(call, message, method, *, step=None, explicit=False, finish_reason=None):
    if isinstance(message, str):
        message = {"content": message}
    message = obj(message)
    result = Delivery(source=call, step=step)
    finish = str(finish_reason or message.get("finished_reason") or call.get("finish_reason") or "")
    reasons = {reason.strip().lower().replace("-", "_") for reason in finish.split(",")}
    if (any(failed_finish(reason) for reason in reasons)
            or str(call.get("status_code")).lower() in {"error", "failed", "status_code_error", "2"}
            or message.get("error") or message.get("refusal")):
        return replace(result, reason="failed_output")
    if (reasons & STOP_REASONS or message.get("role", "assistant") != "assistant" or message.get("is_last") is False
            or any(message.get(key) for key in ("tool_calls", "function_call"))):
        return replace(result, reason="intermediate")
    content = message.get("parts", message.get("content"))
    structured_output = message.get("structured_output")
    if explicit and content is None and structured_output is None:
        structured_output = message.get("output", message.get("result"))
    if isinstance(content, list):
        requests = [index for index, part in enumerate(content) if isinstance(part, dict)
                    and isinstance(part.get("type"), str) and part["type"] in TOOL_REQUESTS]
        if requests:
            if not explicit:
                return replace(result, reason="intermediate")
            # A root Agent may aggregate progress and tool requests. Use only
            # its delivered blocks after the last recorded tool request.
            content = content[requests[-1] + 1:]
    if blob_count(content) or blob_count(structured_output) or "_trajectory_blob_ref" in message:
        return replace(result, reason="external_reference")
    text = content_text(content)
    if not text:
        if isinstance(structured_output, (dict, list)) and structured_output:
            text = structured(structured_output)
        elif isinstance(structured_output, str):
            text = structured_output.strip()
    return Delivery(method, call, text, step) if text else replace(result, reason="empty")


def gdeclaw_record(call, *, resolved=True):
    if resolved and (completion := call.get("resolved_completion")):
        return completion
    types = {"LLM": "model.call.completed", "message.observed": "message.observed", "AGENT": "trace.completed"}
    return next((row for row in reversed(call["raw"]["records"]) if row["type"] == types.get(call["kind"])), None)


def gdeclaw_order(call):
    return call["end_order"] if call["end_order"] is not None else call["start_order"] if call["start_order"] is not None else -1


def gdeclaw_output(call, reader):
    if reader is None:
        return call["output"]
    fields = {"LLM": {"response", "output"}, "message.observed": {"message"}}[call["kind"]]
    for number in reversed(call["records"]):
        if reader.records[number - 1]["type"] in {"message.observed", "model.call.completed"}:
            try:
                event, _ = reader.event(number, fields, follow_messages=False)
            except ArchiveBodyLimit:
                return {"content": {UNAVAILABLE: "size_limit"}}
            data = obj(event.get("data"))
            output = next((data[key] for key in ("response", "output", "message") if data.get(key) is not None), None)
            if output is None and call["kind"] == "LLM":
                try:
                    streamed, _ = reader.event(number, {"stream", "chunks"}, follow_messages=False)
                except ArchiveBodyLimit:
                    return {"content": {UNAVAILABLE: "size_limit"}}
                choice = model_choice(stream_response(obj(streamed.get("data"))) or {})
                if choice.get("message"):
                    output = {**choice["message"], "finished_reason": choice.get("finish_reason") or "incomplete"}
            return output
    return None


def completed_message(root, messages, scoped, turn, reader=None):
    observed = defaultdict(list)
    end = gdeclaw_order(root)
    for call in scoped:
        if call["kind"] == "message.observed" and gdeclaw_order(call) <= end:
            if (record := gdeclaw_record(call)) and isinstance(record.get("id"), str):
                observed[record["id"]].append(call)
    responses, unresolved = [], []
    for index, item in enumerate(messages):
        reference = obj(item).get("message_event_id")
        if not isinstance(reference, str) or not reference:
            continue
        prior = observed.get(reference, [])
        matches = [call for call in prior if gdeclaw_order(call) >= turn]
        if not prior or len(matches) > 1:
            unresolved.append((index, "ambiguous_reference" if matches else "missing_reference"))
        elif matches and obj(matches[0]["output"]).get("role") in {"assistant", None}:
            output = gdeclaw_output(matches[0], reader)
            if obj(output).get("role") == "assistant":
                responses.append((index, matches[0], output))
    chosen = max(responses, key=lambda entry: gdeclaw_order(entry[1]), default=None)
    if unresolved and (chosen is None or unresolved[-1][0] > chosen[0]):
        return Delivery(unresolved[-1][1], root, step=end)
    if chosen:
        _, call, output = chosen
        return candidate(call, output, "completion_reference", step=gdeclaw_order(call))
    return None


def gdeclaw_delivery(calls, by_span, scopes, reader=None):
    root = root_agent(calls, scopes)
    owner = root["span_id"] if root else None
    scoped = [call for call in calls if scopes[call["span_id"]] == owner
              and call["kind"] in {"LLM", "message.observed"}]
    if root is None:
        trace_ids = {record["trace"] for call in scoped for record in call["raw"]["records"] if record.get("trace")}
        if len(trace_ids) > 1:
            return Delivery("ambiguous_scope")
    roles = {}
    for call in scoped:
        if call["kind"] != "message.observed":
            continue
        role = obj(call["output"]).get("role")
        roles[call["span_id"]] = role or obj(gdeclaw_output(call, reader)).get("role")
    turn = max((gdeclaw_order(call) for call in scoped if roles.get(call["span_id"]) == "user"), default=-1)
    if root and (completion := gdeclaw_record(root)) and gdeclaw_order(root) > turn:
        data = obj(completion.get("data"))
        # Validate native message IDs against the original capture. The normalized
        # completion supplies inline bodies for display and the explicit output.
        original = gdeclaw_record(root, resolved=False)
        if reader is not None:
            number = next(number for number in reversed(root["records"])
                          if reader.records[number - 1]["type"] == "trace.completed")
            original = reader.raw(number)
            try:
                resolved, _ = reader.event(number, {"output", "structured_output", "messages"}, follow_messages=False)
                data = obj(resolved.get("data"))
            except ArchiveBodyLimit:
                data = {"output": {"content": {UNAVAILABLE: "size_limit"}}}
        messages = obj(original.get("data")).get("messages", data.get("messages"))
        reference = completed_message(root, messages, scoped, turn, reader) if isinstance(messages, list) else None
        if reference and reference.text:
            return reference
        if data.get("output") is not None or data.get("structured_output") is not None:
            output = data.get("output")
            message = output if isinstance(output, dict) and any(
                key in output for key in ("content", "parts", "structured_output", "role", "tool_calls")
            ) else {"content": output, "structured_output": data.get("structured_output")}
            if not isinstance(message, dict) or message.get("role", "assistant") == "assistant":
                result = candidate(root, message, "agent_output", explicit=True, step=gdeclaw_order(root))
                if result.text:
                    return result
                reference = reference or result
        if reference:
            return reference

    activity = [call for call in scoped if gdeclaw_order(call) > turn and (
        call["kind"] == "LLM" or roles.get(call["span_id"]) == "assistant"
    )]
    last = max(activity, key=gdeclaw_order, default=None)
    if last is None:
        return Delivery()
    order = gdeclaw_order(last)
    if last["kind"] == "LLM" and last.get("start_order") is not None and last["start_order"] <= turn:
        return Delivery("prior_turn", last, step=order)
    method = "assistant_event" if last["kind"] == "message.observed" else "model_output"
    result = candidate(last, gdeclaw_output(last, reader), method, step=order)
    if not result.text:
        return result
    if any(tool_kind(call) and is_descendant(call, owner, by_span) and gdeclaw_order(call) > order
           for call in calls):
        return replace(result, reason="later_tool", text="")
    return result


def span_delivery(trace, calls, by_span, scopes):
    root = root_agent(calls, scopes)
    last_user = next((message for message in reversed(trace.messages) if message.role == "user"), None)
    if root and trace.otel and last_user:
        origins = [by_span[ref.span_id.lower()] for ref in last_user.source_refs if ref.attribute == INPUT
                   and ref.span_id.lower() in by_span]
        if origins and all(call["start_offset_us"] > end_time(root) for call in origins):
            root = None
    owner = root["span_id"] if root else None
    root_result = Delivery()
    if root:
        output = decoded(root["output"])
        if trace.otel and isinstance(output, list):
            output = next(iter(reversed(output)), None)
        if not isinstance(output, dict) or output.get("role", "assistant") == "assistant":
            root_result = candidate(root, output, "agent_output", explicit=True)
            if root_result.text:
                return root_result
    root_blocker = root_result if root_result.reason not in {"empty", "no_candidate"} else None

    is_model = otel_model_call if trace.otel else model_kind
    models = [call for call in calls if scopes[call["span_id"]] == owner and is_model(call)]
    if trace.deepagent:
        kinds = {call["span_id"]: str(call["kind"]).upper() for call in calls}
        in_step = [call for call in models if call_scope(call, by_span, kinds)[1]]
        models = in_step or models
    if not models:
        return root_result
    model = max(models, key=end_time)
    if trace.otel:
        user_step = last_user.step if last_user else -1
        refs = [(message.step, ref.message_index) for message in trace.messages if message.role == "assistant"
                for ref in message.source_refs if ref.attribute == OUTPUT and ref.span_id.lower() == model["span_id"]]
        step, index = max(refs, key=lambda ref: ref[0], default=(-1, None))
        if step < user_step:
            reason = "prior_turn" if refs else "empty"
            return root_blocker or Delivery(reason, model, step=step if refs else None)
        output = decoded(model["output"])
        message = output[index] if isinstance(output, list) and index is not None and 0 <= index < len(output) else None
        result = candidate(model, message, "model_output", step=step if refs else None)
    else:
        output = obj(model["output"])
        choice = model_choice(output)
        result = candidate(model, choice.get("message") or output, "model_output", finish_reason=choice.get("finish_reason"))
    if not result.text:
        return root_blocker or result
    if any(tool_kind(call) and is_descendant(call, owner, by_span) and end_time(call) > end_time(model)
           for call in calls):
        return root_blocker or replace(result, reason="later_tool", text="")
    return result


def observed_delivery(trace, calls, by_span, scopes, reader=None):
    if trace.gdeclaw is not None:
        return gdeclaw_delivery(calls, by_span, scopes, reader)
    if trace.deepagent is not None or trace.otel is not None:
        return span_delivery(trace, calls, by_span, scopes)
    return Delivery()
