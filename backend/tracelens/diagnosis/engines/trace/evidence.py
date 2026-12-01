"""Build a bounded evidence bank from captured tool interactions."""

import json

from tracelens.trajectories.adapters.deepagent import agent_parts, decoded, failed_finish, model_choice, obj, payload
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
        output = decoded(root["output"])
        answer = "\n".join(part["text"] for part in agent_parts(obj(output))
                           if part.get("type") == "text" and isinstance(part.get("text"), str))
        root_message = obj(output)
        content = output if isinstance(output, str) else root_message.get("content")
        if not answer and not root_message.get("tool_calls") and not root_message.get("function_call"):
            answer = message_text(content)
        if answer.strip() and not failed_finish(root["finish_reason"]):
            return root, answer
    owner = root["span_id"] if root else None
    final_model = max((call for call in calls if str(call["kind"]).upper() == "LLM" and scopes[call["span_id"]] == owner),
                      key=end_time, default=None)
    if final_model:
        output = obj(final_model["output"])
        message = obj(model_choice(output).get("message") or output)
        answer = message_text(message.get("content"))
        scope_has_later_tool = any(
            tool_kind(call) and scopes[call["span_id"]] == owner and end_time(call) > end_time(final_model)
            for call in calls
        )
        if answer.strip() and not scope_has_later_tool and not failed_finish(final_model["finish_reason"]) and not any(
            message.get(field) for field in ("tool_calls", "function_call", "refusal")
        ):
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
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return (text[:limit], len(text) > limit) if text.strip() else (None, False)


def tool_kind(call):
    kind = str(call["kind"]).upper()
    return kind == "EXECUTE_TOOL" or kind.startswith("TOOL")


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
    # The normalized call view orders known parents before their children.
    scopes = {}
    for call in calls:
        span_id, parent = call["span_id"], call["parent_id"]
        parent_call = by_span.get(parent)
        scopes[span_id] = (parent if parent_call and str(parent_call["kind"]).upper() in AGENT_KINDS
                           else scopes.get(parent))
    delivery, answer = observed_delivery(trace, calls, by_span, scopes)
    answer, answer_partial = preview(answer, 2000)
    answer_id = "delivery" if delivery else None
    rows, records = {}, {}
    complete, failures = [], []
    coverage = {"missing_arguments": 0, "missing_result": 0, "partial_payload": 0,
                "delivery": "partial" if answer_partial else "available" if delivery else "missing"}
    for call in calls:
        if not tool_kind(call):
            continue
        key = f"T{len(rows) + 1}"
        attrs = tool_attributes(call, otel=trace.otel is not None)
        args, output = decoded(call["input"]), decoded(call["output"])
        name = attrs.get("gen_ai.tool.name") or attrs.get("tool.name") or call["title"]
        failed = tool_failed(call, attrs, output)
        arguments, input_partial = preview(payload(args), 650)
        result, output_partial = preview(payload(output), 950)
        if trace.gdeclaw:
            input_partial = input_partial or bool(blob_count(args))
            output_partial = output_partial or bool(blob_count(output))
        partial = input_partial or output_partial
        coverage["missing_arguments"] += arguments is None
        coverage["missing_result"] += result is None
        coverage["partial_payload"] += partial
        if arguments is not None and result is not None and not partial:
            complete.append(key)
        if failed:
            failures.append(key)
        records[key] = call
        rows[key] = {"tool": str(name)[:160], "arguments": arguments, "result": result, "error_recorded": failed,
                     "duration_ms": round(call["duration_us"] / 1000, 2) if call["duration_us"] is not None else None,
                     "content_truncated": partial}
    if delivery:
        records[answer_id] = delivery

    def relevant(failed, candidate):
        prior, later = records[failed], records[candidate]
        if candidate == answer_id:
            if prior.get("end_order") is not None and later.get("end_order") is not None:
                return later["end_order"] > prior["end_order"]
            return (prior["end_offset_us"] is not None and later["end_offset_us"] is not None
                    and later["end_offset_us"] > prior["end_offset_us"])
        return (scopes.get(prior["span_id"]) == scopes.get(later["span_id"]) and after(prior, later)
                and (rows[candidate]["result"] is not None or rows[candidate]["error_recorded"]))

    # Protect anomalies across the full trace, then their follow-ups. Fill the
    # remaining budget with complete calls before incomplete payloads.
    selected = dict.fromkeys(failures[:MAX_TOOL_CALLS])
    selected_failures = tuple(selected)
    followups = {key: [candidate for candidate in records if candidate != key and relevant(key, candidate)]
                 for key in selected_failures}
    for key, candidates in followups.items():
        later_tools = [candidate for candidate in candidates if candidate != answer_id]
        if later_tools and len(selected) < MAX_TOOL_CALLS:
            closest = next((candidate for candidate in later_tools
                            if rows[candidate]["tool"] == rows[key]["tool"]), later_tools[0])
            selected[closest] = None
    for key in (*complete, *rows):
        if len(selected) >= MAX_TOOL_CALLS:
            break
        selected[key] = None

    allowed = set(selected)
    if delivery:
        allowed.add(answer_id)
    references = {key: locations[call["span_id"]] for key, call in records.items() if key in allowed}
    later = {}
    skipped = []
    for key in failures:
        candidates = followups.get(key)
        included = [candidate for candidate in candidates or [] if candidate in allowed]
        if candidates is None or (candidates and not included):
            skipped.append(locations[records[key]["span_id"]])
        else:
            later[key] = included
    eligible = [key for key in complete if key in selected]
    coverage.update(complete_calls=len(complete), outside_budget=len(complete) - len(eligible))
    return {
        "goal": trace.task_description[:1500],
        "final_delivery": {"id": answer_id, "text": answer, "truncated": answer_partial} if delivery else None,
        "tool_calls": {key: row for key, row in rows.items() if key in selected},
        "efficiency_candidates": eligible,
        "recovery_candidates": later,
    }, references, {
        "tools": len(rows), "observable": len(rows) - coverage["missing_result"], "errors": len(failures),
        "efficiency_coverage": coverage, "skipped_recoveries": skipped,
        "complete_context": bool(delivery and not answer_partial and 0 < len(trace.task_description.strip()) <= 1500),
    }
