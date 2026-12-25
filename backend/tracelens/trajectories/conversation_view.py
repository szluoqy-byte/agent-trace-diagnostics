"""Read-only task input and reply excerpts with links to captured evidence."""

from collections import defaultdict
from dataclasses import dataclass
import json

from .adapters.deepagent import (
    agent_parts, agent_text, call_scope, chat_message, task_prompt,
)
from .adapters.otel_genai import INPUT, OUTPUT, _structured, projected_reply
from .diagnostic_content import decoded, failed_finish, model_choice, obj, payload
from .execution_model import execution_trace, execution_view
from .span_quality import branch_delivery
from .models import trajectory_format
from .registry import registered_adapters
from .gdeclaw_reader import GDEClawReader, read_gdeclaw
from .gdeclaw_preview import message_tail
from .adapters.gdeclaw import blob_count, event_failed, ordered_records
from .adapters.gdeclaw_blobs import ArchiveBodyLimit
from .gdeclaw_replay import stream_response


PAGE_SIZE = 6
EXCERPT_SIZE = 2400
AGENTS = {"agent", "invoke_agent", "invoke_workflow"}
TOOLS = {"tool_call", "tool_calls", "tool_use", "function_call", "tool_result",
         "tool_call_response", "function_result", "tool_output", "function_call_output"}
FILES = {"file", "artifact", "input_file", "output_file"}
TOOL_FINISH = {"tool_calls", "tool_call", "tool_use", "function_call"}
TERMINAL = {"stop", "end_turn", "stop_sequence", "complete", "completed", "success", "finished"}


def normalize_status(value):
    return value.strip().lower().replace("-", "_") if isinstance(value, str) else ""


def kind(call):
    return str(call["kind"]).lower()


def excerpt(text, *, span_id=None, step=None, origin="input", status="recorded"):
    text = (text or "").strip()
    cut = len(text) > EXCERPT_SIZE
    return {"text": text[:EXCERPT_SIZE], "truncated": cut, "origin": origin, "status": status,
            "source": {"span_id": span_id, "step": step} if span_id or step is not None else None}


def render_content(value):
    if value is None or blob_count(value):
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (render_content(part) for part in value)))
    if isinstance(value, dict):
        part = normalize_status(value.get("type"))
        role = value.get("role")
        if role not in (None, "assistant", "user") or part in TOOLS or part in (
            "reasoning", "thinking", "step_start", "step_finish"
        ):
            return ""
        if part in ("text", "input_text", "output_text"):
            return render_content(value.get("text", value.get("content")))
        if part in FILES:
            metadata = obj(value.get("file") or value.get("artifact") or value)
            return " · ".join(dict.fromkeys(metadata[key] for key in (
                "name", "filename", "path", "file_id", "artifact_id", "url")
                if isinstance(metadata.get(key), str) and metadata[key].strip()))
        if value.get("role"):
            return render_content(value.get("parts", value.get("content"))) or render_content(
                value.get("structured_output") or value.get("refusal"))
    return json.dumps(payload(value), ensure_ascii=False, indent=2) if value else ""


def user_text(value):
    if isinstance(value, list):
        users = [part for part in value if obj(part).get("role") == "user"]
        return render_content(users[-1] if users else value if not any(obj(part).get("role") for part in value) else None)
    if isinstance(value, dict) and value.get("role") not in (None, "user"):
        return ""
    return render_content(value)


def response_text(value, *, model=False):
    if isinstance(value, str):
        return render_content(value), False
    message = obj(value)
    if not message:
        return (render_content(value) if not model else ""), False
    if message.get("role") not in (None, "assistant"):
        return "", False
    parts = message.get("parts", message.get("content"))
    tool_part = isinstance(parts, list) and any(normalize_status(obj(part).get("type")) in TOOLS for part in parts)
    pending = bool(message.get("tool_calls") or message.get("function_call") or message.get("is_last") is False
                   or (tool_part and model))
    if pending:
        return "", True
    body = parts or message.get("structured_output") or message.get("refusal")
    if body is None and not model:
        body = message.get("output", message.get("result"))
        if body is None and not any(key in message for key in (
            "parts", "content", "role", "structured_output", "error", "finish_reason", "finished_reason", "success"
        )):
            body = value
    return render_content(body), False


def single_choice(value):
    choices = obj(value).get("choices")
    return model_choice(obj(value)) if isinstance(choices, list) and len(choices) == 1 else {}


def output_excerpt(value, origin, *, span_id=None, step=None, finish=None, failed=False, text=None):
    message = obj(value)
    reasons = {normalize_status(reason) for reason in str(
        finish or message.get("finish_reason") or message.get("finished_reason") or "").split(",")}
    content, pending = response_text(value, model=origin == "model")
    if pending or reasons & TOOL_FINISH:
        return excerpt("", span_id=span_id, step=step, origin=origin, status="incomplete")
    if text is not None:
        content = text
    incomplete = (failed or message.get("refusal") or message.get("error")
                  or any(failed_finish(reason) for reason in reasons)
                  or reasons & {"length", "max_tokens", "incomplete", "cancelled", "aborted", "timeout", "refusal",
                                "running", "in_progress", "pending", "queued", "timed_out"})
    return excerpt(content, span_id=span_id, step=step, origin=origin,
                   status="incomplete" if incomplete else "recorded" if content.strip() else "missing")


def turn(input_=None, output=None):
    return {"input": input_, "output": output}


def scoped_calls(calls):
    """Assign calls to their nearest Agent, preserving distinct root executions."""
    index = {call["span_id"]: call for call in calls}
    owners = {}
    for call in calls:
        path = []
        parent = call.get("parent_id")
        owner = None
        while parent in index and parent not in path:
            ancestor = index[parent]
            if kind(ancestor) in AGENTS:
                owner = parent
                break
            if parent in owners:
                owner = owners[parent]
                break
            path.append(parent)
            parent = ancestor.get("parent_id")
        for span_id in path:
            owners[span_id] = owner
        owners[call["span_id"]] = owner
    return index, owners


def deepagent_turns(data):
    calls = execution_view(data)["calls"]
    index, owners = scoped_calls(calls)
    roots = [call for call in calls if kind(call) == "agent" and not call["subagent"] and not owners[call["span_id"]]]
    by_owner = defaultdict(list)
    for call in calls:
        by_owner[owners[call["span_id"]]].append(call)
    spans = {key: call["raw"] for key, call in index.items()}
    kinds = {key: call["kind"] for key, call in index.items()}

    def execution_turns(root, members, prompt, source):
        rows = []
        current = turn(excerpt(prompt, span_id=source) if prompt else None)
        latest_model = None
        prior = []
        prior_input = []
        prior_end = None
        has_steps = any(kind(call) == "step" for call in members)
        for call in members:
            span_id = call["span_id"]
            if kind(call).startswith("tool"):
                latest_model = None
            if kind(call) != "llm" or (has_steps and not call_scope(call["raw"], spans, kinds)[1]):
                continue
            request = obj(call["input"]).get("messages")
            if isinstance(request, list):
                history = [message for raw in request if (message := chat_message(raw))]
                # Require the previously observed reply and a new message in a growing
                # history. Retries, compacted snapshots and parallel calls add no turns.
                start = call["start_offset_us"]
                sequential = start is not None and prior_end is not None and prior_end <= start
                extension = bool(prior and sequential and history[:len(prior)] == prior)
                incoming = history[len(prior):] if extension else history if not prior and not prompt else []
                users = [message for message in incoming if message[0] == "user"]
                if users:
                    if current["input"] and extension:
                        current["output"] = latest_model
                        rows.append(current)
                        latest_model = None
                        current = turn()
                    if current["input"] is None:
                        current["input"] = excerpt(users[-1][1], span_id=span_id)
                result = obj(call["output"])
                choice = single_choice(result)
                message = obj(choice.get("message"))
                candidate = output_excerpt(message, "model", span_id=span_id,
                                           finish=choice.get("finish_reason") or call["finish_reason"],
                                           failed=call["deepagent_error"])
                # A context rewrite cannot establish which observed user turn a
                # later model belongs to. Wait for a root result or a verified continuation.
                if not prior or extension or (sequential and history == prior_input):
                    latest_model = candidate
                    prior_input = history
                    reply = chat_message(message)
                    prior = [*history, reply] if reply else history
                    prior_end = call["end_offset_us"]
        if root:
            raw = decoded(root["output"])
            files = [part for part in agent_parts(obj(raw)) if normalize_status(part.get("type")) in FILES]
            text = "\n".join(filter(None, [agent_text(raw), render_content(files)]))
            explicit = output_excerpt(raw, "agent", span_id=root["span_id"], finish=root["finish_reason"],
                                      failed=root["deepagent_error"], text=text)
            if explicit["text"] or explicit["status"] == "incomplete":
                latest_model = explicit
        current["output"] = latest_model
        if current["input"] or current["output"]:
            rows.append(current)
        return rows

    turns = []
    for root in roots:
        span_id = root["span_id"]
        prompt = task_prompt(root["raw"])
        if not prompt:
            request = obj(root["input"])
            prompt = next((text for key in ("message", "query", "task", "input", "messages")
                           if (text := user_text(request.get(key)))), "")
        turns.extend(execution_turns(root, by_owner[span_id], prompt, span_id))
    if not roots:
        api = [call for call in calls if kind(call) == "api" and obj(call["input"]).get("AGENT_USER_QUESTION")]
        if len(api) == 1:
            # Missing ancestry cannot prove the relation to arbitrary model output.
            call = api[0]
            turns.append(turn(excerpt(user_text(obj(call["input"])["AGENT_USER_QUESTION"]), span_id=call["span_id"])))
    return turns


def otel_turns(data):
    facts = execution_trace(data)
    calls = facts.as_view()["calls"]
    index, owners = scoped_calls(calls)
    if data.get("linear_error"):
        delivery = branch_delivery(calls, owners, {span.span_id: span.attributes for span in facts.spans})
        if delivery.text:
            return [turn(output=excerpt(delivery.text, origin="agent", span_id=delivery.source["span_id"]))]
        return [turn(output=excerpt("", origin="agent", status="unconfirmed"))]
    turns = []
    current = None
    last_by_root = {}
    packet_cache = {}
    for message in data["messages"]:
        role = message["role"]
        step = message["step"]
        refs = message.get("source_refs") or []
        field = INPUT if role == "user" else OUTPUT
        source = next((ref for ref in refs if ref["attribute"] == field), None)
        call = index.get(source["span_id"].lower()) if source else None
        if role == "user" and call:
            owner = owners[call["span_id"]]
            if owner and owners[owner]:
                continue
            span_id = call["span_id"]
            # A single model request can contain a preloaded conversation.
            # Only its latest user message is the request being answered.
            inputs = _structured(call["input"], INPUT)
            last_user = max((i for i, item in enumerate(inputs or []) if obj(item).get("role") == "user"), default=-1)
            if source.get("message_index") != last_user:
                continue
            current = turn(excerpt(message["content"], span_id=span_id, step=step))
            turns.append(current)
            last_by_root[owner] = current
        elif current is not None and role == "tool":
            current["output"] = None
        elif current is not None and role == "assistant" and call:
            owner = owners[call["span_id"]]
            if last_by_root.get(owner) is not current:
                continue
            span_id = call["span_id"]
            if span_id not in packet_cache:
                packet_cache[span_id] = _structured(call["output"], OUTPUT)
            messages = packet_cache[span_id]
            position = source.get("message_index")
            if isinstance(messages, list) and type(position) is int and 0 <= position < len(messages):
                current["output"] = output_excerpt(projected_reply(messages[position]), "model", span_id=span_id, step=step,
                                                    finish=obj(messages[position]).get("finish_reason") or call["finish_reason"],
                                                    failed=call["status_code"] == 2)
    for owner, root in index.items():
        if kind(root) not in AGENTS or owners[owner] is not None:
            continue
        output = decoded(root["output"])
        if isinstance(output, list) and len(output) == 1:
            result = output_excerpt(output[0], "agent", span_id=owner, finish=root["finish_reason"],
                                    failed=root["status_code"] == 2)
            if result["text"] or result["status"] == "incomplete":
                if owner in last_by_root:
                    last_by_root[owner]["output"] = result
                else:
                    turns.append(turn(output=result))
    return turns


@dataclass
class ArchiveTurn:
    start: int | None = None
    user: int | None = None
    end: int | None = None
    model: int | None = None
    assistant: int | None = None
    last_tool: int = -1
    activity: bool = False


def archive_turns(records):
    """Use raw lifecycle boundaries, even if an exporter reuses a trace ID."""
    children = {row["trace"] for row in records if isinstance(row.get("trace"), str) and row.get("parent_trace")
                and row.get("parent_trace") != row.get("trace")}
    active, starts, turns = {}, {}, []
    for order, (number, row) in enumerate(ordered_records(records)):
        scope = GDEClawReader.scope(row)
        if scope in children:
            continue
        event = row["type"]
        current = active.get(scope)
        role = obj(obj(row.get("data")).get("message")).get("role") if event == "message.observed" else None
        if event == "trace.started":
            if current is None or current.start is not None or current.activity:
                current = ArchiveTurn()
                turns.append(current)
                active[scope] = current
            current.start = number
        elif role == "user":
            if current is None or current.user is not None or current.activity:
                current = ArchiveTurn()
                turns.append(current)
                active[scope] = current
            current.user = number
        elif event in ("trace.completed", "trace.failed", "trace.error", "trace.cancelled", "trace.timeout"):
            if current is None:
                current = ArchiveTurn()
                turns.append(current)
            current.end = number
            active.pop(scope, None)
        elif current is not None:
            if role == "assistant":
                current.assistant = number
                current.activity = True
            elif event == "model.call.started":
                current.activity = True
                if isinstance(row.get("call"), str) and row["call"]:
                    starts[scope, row["call"]] = current
            elif event in ("model.call.completed", "model.call.error"):
                if isinstance(row.get("call"), str) and starts.get((scope, row["call"])) is current:
                    current.model = number
            elif event.startswith("tool."):
                current.last_tool = order
                current.activity = True
    return turns


def archive_turn(reader, row):
    def read(number, fields):
        try:
            event, links = reader.event(number, fields, follow_messages=False)
        except ArchiveBodyLimit:
            return {}, True
        return obj(event.get("data")), any(link["status"] != "resolved" for link in links)

    input_ = None
    if number := row.user:
        data, missing = read(number, {"message"})
        input_ = excerpt(user_text(data.get("message")), step=reader.order[number],
                         status="unavailable" if missing else "recorded")
    if row.start and (not input_ or not input_["text"]):
        data, missing = read(row.start, {"input"})
        text = user_text(data.get("input"))
        if text or not input_:
            input_ = excerpt(text, step=reader.order[row.start], status="unavailable" if missing else "recorded")

    output = None
    if number := row.end:
        raw = reader.raw(number)
        data, missing = read(number, {"output", "structured_output", "response", "result", "status", "error"})
        value = next((data[key] for key in ("output", "structured_output", "response", "result") if data.get(key) is not None), None)
        failed = (raw["type"] != "trace.completed" or event_failed(raw)
                  or event_failed({**raw, "data": data}))
        output = output_excerpt(value, "agent", step=reader.order[number], finish=data.get("status"), failed=failed)
        if not output["text"] and not failed:
            references, missing_refs = read(number, {"messages"})
            missing |= missing_refs
            boundary = reader.order[row.user or row.start] if row.user or row.start else -1
            refs = references.get("messages")
            for ref in reversed(refs if isinstance(refs, list) else []):
                reference = obj(ref).get("message_event_id")
                if not isinstance(reference, str) or not reference:
                    continue
                matches = reader.earlier_messages(raw, reference, number)
                if len(matches) != 1:
                    missing = True
                    break
                if reader.order[matches[0]] < boundary:
                    continue
                try:
                    message, partial = message_tail(reader, matches[0])
                except ArchiveBodyLimit:
                    missing = True
                    break
                if message.get("role") == "assistant":
                    missing |= partial
                    if not partial:
                        output = output_excerpt(message, "agent", step=reader.order[matches[0]])
                    break
            if not output["text"] and missing:
                output["status"] = "unavailable"

    if row.assistant and reader.order[row.assistant] > row.last_tool and (not output or output["status"] == "missing"):
        try:
            message, missing = message_tail(reader, row.assistant)
        except ArchiveBodyLimit:
            message, missing = {}, True
        finish = message.get("finish_reason") or message.get("finished_reason")
        if not missing and (message.get("is_last") is True or normalize_status(finish) in TERMINAL):
            output = output_excerpt(message, "agent", step=reader.order[row.assistant])

    if row.model and reader.order[row.model] > row.last_tool and (not output or output["status"] in {"missing", "unavailable"}):
        data, missing = read(row.model, {"response", "output"})
        response = data.get("response") or data.get("output")
        raw = reader.raw(row.model)
        if not response:
            response = stream_response(obj(raw.get("data")))
        choice = single_choice(response)
        message = choice.get("message") if choice else response
        finish = choice.get("finish_reason") or obj(message).get("finished_reason") or obj(message).get("finish_reason")
        later_assistant = row.assistant and reader.order[row.assistant] > reader.order[row.model]
        if (not later_assistant or (output and output["status"] == "unavailable")) and not missing and (
                            normalize_status(finish) in TERMINAL or failed_finish(finish)
                            or obj(message).get("refusal") or normalize_status(finish) in {"length", "max_tokens"}):
            output = output_excerpt(message, "model", step=reader.order[row.model], finish=finish, failed=event_failed(raw))
    if not output and not row.end and row.activity:
        output = excerpt("", status="incomplete", origin="agent")
    return turn(input_, output)


def conversation_view(data, offset=0):
    adapter = registered_adapters().get(trajectory_format(data))
    if adapter and adapter.conversation:
        return adapter.conversation(data, offset)
    if data.get("linear_error"):
        return turn_page(data, [], offset)
    rows = []
    if data.get("adapter_source"):
        # Only the last assistant message in a user turn can be a recorded answer.
        for message in data["messages"]:
            if message["role"] == "user":
                rows.append(turn(excerpt(message["content"], step=message["step"])))
            elif rows and message["role"] != "system":
                rows[-1]["output"] = (output_excerpt(message["content"], "agent", step=message["step"])
                                      if message["role"] == "assistant" else None)
    return turn_page(data, rows, offset)


def turn_page(data, rows, offset):
    source = data.get("gdeclaw")
    if not rows:
        rows = [turn()]
    number = len(rows)
    end = max(0, number - offset)
    selected = rows[max(0, end - PAGE_SIZE):end]
    if source and selected and isinstance(selected[0], ArchiveTurn):
        with read_gdeclaw(source) as reader:
            selected = [archive_turn(reader, row) for row in selected]
    result = []
    for index, row in enumerate(reversed(selected), offset):
        ordinal = number - index
        if not row["input"] and ordinal == 1 and data.get("task_description"):
            row["input"] = excerpt(data["task_description"])
        result.append({"number": ordinal, **row})
    return {"total": number, "turns": result, "next_offset": offset + len(result) if end > len(result) else None}
