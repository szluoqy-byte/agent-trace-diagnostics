"""Read-only task input and reply excerpts with links to captured evidence."""

import json

from .body_references import blob_count
from .diagnostic_content import failed_finish, model_choice, obj, payload
from .registry import reader_for

PAGE_SIZE = 6
EXCERPT_SIZE = 2400
TOOLS = {"tool_call", "tool_calls", "tool_use", "function_call", "tool_result",
         "tool_call_response", "function_result", "tool_output", "function_call_output"}
FILES = {"file", "artifact", "input_file", "output_file"}
TOOL_FINISH = {"tool_calls", "tool_call", "tool_use", "function_call"}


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


def conversation_view(data, offset=0):
    adapter = reader_for(data)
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


def turn_page(data, rows, offset, *, resolve=None):
    number = len(rows) or 1
    end = max(0, number - offset)
    selected = (rows or [turn()])[max(0, end - PAGE_SIZE):end]
    if resolve and rows and selected:
        selected = resolve(selected)
    result = []
    for index, row in enumerate(reversed(selected), offset):
        ordinal = number - index
        if not row["input"] and ordinal == 1 and data.get("task_description"):
            row["input"] = excerpt(data["task_description"])
        result.append({"number": ordinal, **row})
    return {"total": number, "turns": result, "next_offset": offset + len(result) if end > len(result) else None}
