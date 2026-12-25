"""Resolve indexed tool bodies and final-turn delivery within one GDEClaw archive."""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace

from ..body_references import UNAVAILABLE, blob_count
from ..diagnostic_content import decoded, failed_finish, model_choice, obj, payload
from ..execution_model import execution_view
from ..quality_delivery import (
    MODEL_TERMINALS,
    STOP_REASONS,
    TOOL_BOUNDARIES,
    UNAVAILABLE_DELIVERY,
    Delivery,
    candidate,
    finish_reasons,
    is_descendant,
    tool_kind,
)
from ..quality_evidence import QualitySource, ToolPayload, tool_failed
from .blobs import ArchiveBodyLimit
from .events import execution_failed, tool_evidence_result
from .reader import read_gdeclaw
from .replay import stream_response
from .view import payload_field

GDECLAW_TOOL_EVIDENCE_VERSION = "gdeclaw-tool-evidence-v6"
TOOL_PAYLOAD_FIELDS = {"input", "arguments", "response", "output", "result"}
EXECUTION_SIGNALS = ("status", "timed_out", "exit_code", "signal")


@contextmanager
def gdeclaw_quality(trace):
    data = trace.model_dump()
    source = data["gdeclaw"]
    if source.get("archive"):
        with read_gdeclaw(source) as reader:
            yield GDEClawQuality(trace, execution_view(data, hydrate=False), reader)
    else:
        yield GDEClawQuality(trace, execution_view(data))


class GDEClawQuality(QualitySource):
    recorded_order_first = True

    def __init__(self, trace, view, reader=None):
        super().__init__(trace, view)
        self.reader = reader
        self.lazy = reader is not None

    def delivery(self):
        return gdeclaw_delivery(self.root(), self.calls, self.by_span, self.scopes, self.reader)

    def read_tool(self, call):
        if self.reader is not None:
            args, output, result, execution = tool_payload(call, self.reader)
        else:
            args, output = map(decoded, (call["input"], call["output"]))
            execution = execution_signals(payload_field(reversed(call["raw"]["records"]), "execution"))
            result = tool_evidence_result(output, execution=execution)
        return ToolPayload(
            name=call["title"], arguments=payload(args), result=payload(result), execution=execution,
            failed=tool_failed(call, output) or execution_failed(execution or {}),
            unavailable=bool(blob_count(args) or blob_count(result)),
        )


def execution_signals(execution):
    data = obj(execution)
    return {key: data[key] for key in EXECUTION_SIGNALS if type(data.get(key)) in (str, int, bool)}


def tool_payload(call, reader):
    fields = TOOL_PAYLOAD_FIELDS | {"tool_name", "state", "execution"}
    captured = []
    try:
        for number in call["records"]:
            record = reader.raw(number)
            data = obj(record.get("data")).copy()
            for key in TOOL_PAYLOAD_FIELDS & data.keys():
                value = decoded(data[key])
                if isinstance(value, (dict, list)):
                    data[key] = value
            captured.append(reader.event(number, fields, record={**record, "data": data})[0])
    except ArchiveBodyLimit:
        missing = {UNAVAILABLE: "size_limit"}
        output = missing if call["has_output"] else None
        return missing if call["has_input"] else None, output, output, None
    args = decoded(payload_field(captured, "input", "arguments"))
    execution = execution_signals(payload_field(reversed(captured), "execution"))
    for record in reversed(captured):
        value = payload_field((record,), "response", "output", "result")
        if value is not None:
            output = decoded(value)
            data = obj(record.get("data"))
            result = tool_evidence_result(output, name=data.get("tool_name"), state=data.get("state"), execution=execution)
            return args, output, result, execution
    return args, None, None, execution


def gdeclaw_record(call, *, resolved=True):
    if resolved and (completion := call.get("resolved_completion")):
        return completion
    types = {"LLM": "model.call.completed", "message.observed": "message.observed", "AGENT": "trace.completed"}
    return next((row for row in reversed(call["raw"]["records"]) if row["type"] == types.get(call["kind"])), None)


def gdeclaw_order(call):
    return call["end_order"] if call["end_order"] is not None else call["start_order"] if call["start_order"] is not None else -1


def gdeclaw_output(call, reader, *, expand_blocks=True):
    if reader is None:
        return call["output"]
    fields = {"LLM": {"response", "output"}, "message.observed": {"message"}}[call["kind"]]
    for number in reversed(call["records"]):
        if reader.records[number - 1]["type"] in {"message.observed", "model.call.completed"}:
            try:
                event, _ = reader.event(number, fields, follow_messages=False, expand_blocks=expand_blocks)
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


def snapshot_output(call, reader):
    output = gdeclaw_output(call, reader, expand_blocks=False)
    message = obj(output)
    field = "parts" if "parts" in message else "content"
    if reader is None or not reader.resolver or not isinstance(content := message.get(field), list):
        return output

    def boundary(block):
        kind = block.get("type") if isinstance(block, dict) else None
        return blob_count(block) or isinstance(kind, str) and kind in TOOL_BOUNDARIES

    try:
        tail, _ = reader.resolver.expand(content, stop_at=boundary)
    except ArchiveBodyLimit:
        tail = [{UNAVAILABLE: "size_limit"}]
    return {**message, field: tail}


def completed_message(root, messages, scoped, roles, turn, reader=None):
    observed = defaultdict(list)
    end = gdeclaw_order(root)
    root_trace = (gdeclaw_record(root, resolved=False) or {}).get("trace")
    for call in scoped:
        if call["kind"] == "message.observed" and gdeclaw_order(call) < end:
            if (record := gdeclaw_record(call)) and record.get("trace") == root_trace and isinstance(record.get("id"), str):
                observed[record["id"]].append(call)
    responses, unresolved = [], []
    for index, item in enumerate(messages):
        reference = obj(item).get("message_event_id")
        if not isinstance(reference, str) or not reference:
            continue
        prior = observed.get(reference, [])
        if len(prior) != 1:
            unresolved.append((index, "ambiguous_reference" if prior else "missing_reference"))
        elif gdeclaw_order(call := prior[0]) > turn and roles.get(call["span_id"]) == "assistant":
            responses.append((index, call))
    chosen = max(responses, key=lambda entry: gdeclaw_order(entry[1]), default=None)
    if unresolved and (chosen is None or unresolved[-1][0] > chosen[0]):
        return Delivery(unresolved[-1][1], root, step=end)
    if chosen:
        _, call = chosen
        return candidate(call, snapshot_output(call, reader), "completion_reference", explicit=True, step=gdeclaw_order(call))
    return None


def gdeclaw_activity_candidate(call, reader, turn, last_tool, *, require_terminal=False):
    order = gdeclaw_order(call)
    is_model = call["kind"] == "LLM"
    if is_model and call.get("start_order") is not None and call["start_order"] <= turn:
        return Delivery("prior_turn", call, step=order)
    output = gdeclaw_output(call, reader)
    finish = None
    if is_model and (choice := model_choice(obj(output))):
        envelope = obj(output)
        output = {**obj(choice.get("message")), **{key: envelope[key] for key in ("error", "refusal") if key in envelope}}
        finish = choice.get("finish_reason")
    method = "model_output" if is_model else "assistant_event"
    result = candidate(call, output, method, step=order, finish_reason=finish)
    if not result.text:
        return result
    if require_terminal:
        reasons = finish_reasons(call, obj(output), finish)
        if not reasons or not reasons <= MODEL_TERMINALS:
            return replace(result, reason="intermediate", text="")
    if last_tool > order:
        return replace(result, reason="later_tool", text="")
    return result


def root_completion_delivery(root, completion, scoped, roles, turn, reader):
    end = gdeclaw_order(root)
    data = obj(completion.get("data"))
    original = gdeclaw_record(root, resolved=False)
    if reader is not None:
        number = next(number for number in reversed(root["records"])
                      if reader.records[number - 1]["type"] == "trace.completed")
        original = reader.raw(number)
        try:
            resolved, _ = reader.event(number, {"output", "structured_output", "messages", "status", "error"},
                                       follow_messages=False, expand_blocks=False, record=original)
            data = obj(resolved.get("data"))
        except ArchiveBodyLimit:
            data = {"output": {UNAVAILABLE: "size_limit"}}
    status = str(data.get("status") or root.get("status_code") or "").strip().lower().replace("-", "_")
    if status in {"2", "timed_out", "aborted"} or failed_finish(status) or status in STOP_REASONS or data.get("error"):
        return Delivery("failed_output", root, step=end)
    if status in {"running", "in_progress", "pending", "queued"}:
        return Delivery("intermediate", root, step=end)
    # Message IDs must be checked against the original capture before block expansion.
    messages = obj(original.get("data")).get("messages", data.get("messages"))
    reference = completed_message(root, messages, scoped, roles, turn, reader) if isinstance(messages, list) else None
    if reference and reference.text:
        return reference
    if data.get("output") is None and data.get("structured_output") is None:
        return reference
    if reader and reader.resolver:
        try:
            data, _ = reader.resolver.expand({key: data[key] for key in ("output", "structured_output") if key in data})
        except ArchiveBodyLimit:
            data = {"output": {UNAVAILABLE: "size_limit"}}
    output = data.get("output")
    message = output if isinstance(output, dict) and any(
        key in output for key in ("content", "parts", "structured_output", "role", "tool_calls")
    ) else {"content": output, "structured_output": data.get("structured_output")}
    if obj(message).get("role", "assistant") != "assistant":
        return reference
    result = candidate(root, message, "agent_output", explicit=True, step=end)
    return result if result.text else reference or result


def gdeclaw_delivery(root, calls, by_span, scopes, reader=None):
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
        roles[call["span_id"]] = role or obj(gdeclaw_output(call, reader, expand_blocks=False)).get("role")
    turn = max((gdeclaw_order(call) for call in scoped if roles.get(call["span_id"]) == "user"), default=-1)
    completion = gdeclaw_record(root) if root and gdeclaw_order(root) > turn else None
    reference = root_completion_delivery(root, completion, scoped, roles, turn, reader) if completion else None
    if reference and reference.reason not in UNAVAILABLE_DELIVERY:
        return reference
    activity = [call for call in scoped if gdeclaw_order(call) > turn
                and (not completion or gdeclaw_order(call) < gdeclaw_order(root))
                and (call["kind"] == "LLM" or roles.get(call["span_id"]) == "assistant")]
    last = max(activity, key=gdeclaw_order, default=None)
    if last is None:
        return reference or Delivery()
    tools = [call for call in calls if tool_kind(call) and is_descendant(call, owner, by_span)]
    last_tool = max((gdeclaw_order(call) for call in tools), default=-1)
    result = reference or gdeclaw_activity_candidate(last, reader, turn, last_tool)
    if not completion or result.reason not in UNAVAILABLE_DELIVERY:
        return result
    # A verified model terminal can replace an unreadable delivery, but not
    # a newer unrelated assistant action or an unfinished tool in this turn.
    if last["kind"] == "message.observed" and last is not result.source:
        if gdeclaw_activity_candidate(last, reader, turn, last_tool).reason not in UNAVAILABLE_DELIVERY:
            return result
    if any(call["end_order"] is None and gdeclaw_order(call) > turn for call in tools):
        return result
    model = max((call for call in activity if call["kind"] == "LLM"), key=gdeclaw_order, default=None)
    if model is None:
        return result
    fallback = gdeclaw_activity_candidate(model, reader, turn, last_tool, require_terminal=True)
    return fallback if fallback.text else result
