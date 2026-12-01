"""Build a bounded evidence bank from captured tool interactions."""

import json

from tracelens.trajectories.adapters.deepagent import agent_parts, decoded, model_choice, obj, payload
from tracelens.trajectories.adapters.gdeclaw import blob_count, message_text
from tracelens.trajectories.adapters.otel_genai import OUTPUT, _attributes
from tracelens.trajectories.execution_view import execution_view


MAX_TOOL_CALLS = 32
AGENT_KINDS = {"AGENT", "INVOKE_AGENT", "AGENT_TASK"}


def tool_attributes(call, *, otel):
    raw = call["raw"]
    return _attributes(raw.get("attributes") or []) if otel else obj(raw.get("attributes"))


def tool_failed(call, attrs, output):
    response = output if isinstance(output, dict) else {}
    http_status = attrs.get("http.response.status_code", attrs.get("http.status_code", ""))
    return (
        str(call["status_code"]).lower() in {"2", "error", "status_code_error", "failed"}
        or str(call["finish_reason"]).lower().replace("-", "_") in {"error", "failed", "timeout", "content_filter"}
        or attrs.get("success") is False or bool(attrs.get("error.type") or attrs.get("error.message"))
        or (str(http_status).isdigit() and int(http_status) >= 400)
        or response.get("success") is False or response.get("isError") is True or bool(response.get("error"))
    )


def observed_delivery(trace, calls, by_span, scopes):
    if trace.gdeclaw is not None:
        activity = [call for call in calls if call["kind"] in {"LLM", "TOOL", "message.observed"}]
        last = max(activity, key=lambda call: max(
            row["seq"] for row in call["raw"]["records"]), default=None)
        if last is None or last["kind"] == "TOOL" or last["status_code"] == "error":
            return None, ""
        output = obj(last["output"])
        if last["kind"] == "message.observed" and output.get("role") != "assistant":
            return None, ""
        content = output.get("content")
        if (output.get("tool_calls") or blob_count(content)
                or (isinstance(content, list) and any(isinstance(block, dict)
                    and block.get("type") in {"tool_call", "tool_use"} for block in content))):
            return None, ""
        return last, message_text(content)
    if trace.otel is not None:
        terminal = trace.messages[-1]
        for ref in terminal.source_refs:
            if terminal.role != "assistant" or ref.attribute != OUTPUT or ref.span_id not in by_span:
                continue
            call = by_span[ref.span_id]
            messages = decoded(call["output"])
            index = ref.message_index
            if not isinstance(messages, list) or index is None or not 0 <= index < len(messages):
                continue
            message = messages[index]
            if not isinstance(message, dict):
                continue
            parts = message.get("parts") or []
            if any(isinstance(part, dict) and part.get("type") == "tool_call" for part in parts):
                continue
            if terminal.content.strip():
                return call, terminal.content
        return None, ""
    if not trace.deepagent:
        return None, ""
    roots = [call for call in calls if str(call["kind"]).upper() == "AGENT" and scopes[call["span_id"]] is None]
    root = max(roots, key=end_time, default=None)
    if root:
        answer = "\n".join(part["text"] for part in agent_parts(obj(root["output"]))
                           if part.get("type") == "text" and isinstance(part.get("text"), str))
        if answer.strip():
            return root, answer
    owner = root["span_id"] if root else None
    final_model = max((call for call in calls if str(call["kind"]).upper() == "LLM" and scopes[call["span_id"]] == owner),
                      key=end_time, default=None)
    if final_model:
        output = obj(final_model["output"])
        message = obj(model_choice(output).get("message") or output)
        answer = message.get("content")
        if isinstance(answer, str) and answer.strip() and not message.get("tool_calls"):
            return final_model, answer
    return None, ""


def end_time(call):
    return call["end_offset_us"] if call["end_offset_us"] is not None else -1


def after(previous, following):
    end, start = previous["end_offset_us"], following["start_offset_us"]
    if end is not None and start is not None:
        return start >= end
    end, start = previous.get("end_order"), following.get("start_order")
    return end is not None and start is not None and start > end


def preview(value, limit):
    if value is None:
        return None, False
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text[:limit], len(text) > limit


def build_evidence(trace):
    view = execution_view(trace.model_dump())
    calls = view["calls"]
    by_span = {call["span_id"]: call for call in calls}
    steps = {}
    for source in view["message_sources"]:
        if source["primary"]:
            # A span can supply several messages. Keep its first mapped step.
            steps.setdefault(source["span_id"], source["step"])

    def location(call, number):
        return {"span_id": call["span_id"], "step": steps.get(call["span_id"]),
                "call_number": number, "title": call["title"]}

    locations = {call["span_id"]: location(call, index) for index, call in enumerate(calls, 1)}
    tools = []
    otel = trace.otel is not None
    for call in calls:
        kind = str(call["kind"]).upper()
        if kind != "EXECUTE_TOOL" and not kind.startswith("TOOL"):
            continue
        attrs = tool_attributes(call, otel=otel)
        output = decoded(call["output"])
        name = attrs.get("gen_ai.tool.name") or attrs.get("tool.name") or call["title"]
        tools.append((call, str(name), decoded(call["input"]), output, tool_failed(call, attrs, output)))

    # The normalized call view orders known parents before their children.
    scopes = {}
    for call in calls:
        span_id, parent = call["span_id"], call["parent_id"]
        parent_call = by_span.get(parent)
        scopes[span_id] = (parent if parent_call and str(parent_call["kind"]).upper() in AGENT_KINDS
                           else scopes.get(parent))
    delivery, answer = observed_delivery(trace, calls, by_span, scopes)
    if not answer.strip():
        delivery = None
    answer, answer_partial = preview(answer, 2000)
    answer_id = "delivery" if delivery else None
    selected = tools[:MAX_TOOL_CALLS]
    references = {f"T{index}": locations[call["span_id"]]
                  for index, (call, _, _, _, _) in enumerate(selected, 1)}
    records = {key: call for key, (call, _, _, _, _) in zip(references, selected, strict=True)}
    if delivery:
        references[answer_id] = locations[delivery["span_id"]]
        records[answer_id] = delivery
    rows = {}
    complete = set()
    failures = set()
    for index, (call, name, args, output, failed) in enumerate(selected, 1):
        key = f"T{index}"
        arguments, input_partial = preview(payload(args), 650)
        result, output_partial = preview(payload(output), 950)
        if trace.gdeclaw:
            input_partial = input_partial or bool(blob_count(args))
            output_partial = output_partial or bool(blob_count(output))
        if arguments is not None and result is not None and not (input_partial or output_partial):
            complete.add(key)
        if failed:
            failures.add(key)
        rows[key] = {"tool": name[:160], "arguments": arguments, "result": result, "error_recorded": failed,
                     "duration_ms": round(call["duration_us"] / 1000, 2) if call["duration_us"] is not None else None,
                     "content_truncated": input_partial or output_partial}

    def relevant(failed, candidate):
        prior, later = records[failed], records[candidate]
        if candidate == answer_id:
            if prior.get("end_order") is not None and later.get("end_order") is not None:
                return later["end_order"] > prior["end_order"]
            return (prior["end_offset_us"] is not None and later["end_offset_us"] is not None
                    and later["end_offset_us"] > prior["end_offset_us"])
        return after(prior, later) and scopes.get(prior["span_id"]) == scopes.get(later["span_id"])

    later = {key: [candidate for candidate in records if candidate != key and relevant(key, candidate)]
             for key in rows if key in failures}
    return {
        "goal": trace.task_description[:1500],
        "final_delivery": {"id": answer_id, "text": answer, "truncated": answer_partial} if delivery else None,
        "tool_calls": rows, "efficiency_candidates": [key for key in rows if key in complete],
        "recovery_candidates": later,
    }, references, {
        "tools": len(tools), "observable": sum(output is not None for _, _, _, output, _ in tools),
        "errors": sum(failed for _, _, _, _, failed in tools),
        "complete_context": bool(delivery and not answer_partial and 0 < len(trace.task_description.strip()) <= 1500),
    }
