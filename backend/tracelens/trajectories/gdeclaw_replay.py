"""Reassemble the recorded request and response for one model invocation."""

import json

from .adapters.deepagent import payload
from .adapters.gdeclaw import blob_count, object_value
from .gdeclaw_reader import read_gdeclaw
from .replay import system_already_recorded

REQUEST_FIELDS = {"request", "input", "messages", "tools", "toolset", "toolset_ref", "model_config",
                  "model_config_ref", "structured_output", "system", "system_instructions", "model",
                  "temperature", "top_p", "max_tokens", "max_completion_tokens", "tool_choice",
                  "parallel_tool_calls", "response_format", "presence_penalty", "frequency_penalty",
                  "seed", "stop", "functions", "function_call"}
SYSTEM_FIELDS = ("system_instructions", "system")


def message_body(value):
    if isinstance(value, dict) and isinstance(value.get("message"), dict):
        return value["message"]
    return value


def chat_message(value):
    value = message_body(value)
    if not isinstance(value, dict):
        return value
    content = value.get("content", value.get("parts"))
    if not isinstance(content, list):
        return value
    message = dict(value)
    parts = []
    calls = list(value.get("tool_calls") or [])
    for part in content:
        if not isinstance(part, dict):
            parts.append(part)
            continue
        kind = part.get("type")
        if kind in ("text", "output_text") and isinstance(text := part.get("text", part.get("content")), str):
            parts.append({"type": "text", "text": text})
        elif kind in ("tool_call", "tool_use") and part.get("id") and part.get("name"):
            arguments = part.get("arguments", part.get("input"))
            calls.append({"type": "function", "id": part["id"], "function": {
                "name": part["name"], "arguments": arguments if isinstance(arguments, str)
                else json.dumps(arguments, ensure_ascii=False),
            }})
        else:
            parts.append(part)
    message["content"] = parts or None
    if calls:
        message["tool_calls"] = calls
    return message


def chat_messages(value):
    source = object_value(message_body(value))
    content = source.get("content", source.get("parts"))
    if not isinstance(content, list) or not any(
        object_value(part).get("type") in {"tool_result", "tool_call_response"} for part in content
    ):
        return [chat_message(value)]
    output, pending = [], []
    for part in content:
        item = object_value(part)
        call = item.get("tool_use_id") or item.get("tool_call_id") or item.get("id")
        if item.get("type") not in {"tool_result", "tool_call_response"} or not isinstance(call, str):
            pending.append(part)
            continue
        if pending:
            output.append(chat_message({**source, "content": pending}))
            pending = []
        result = item.get("content", item.get("response", item.get("output")))
        output.append({"role": "tool", "tool_call_id": call, "content": result if isinstance(result, str)
                       else json.dumps(result, ensure_ascii=False)})
    if pending:
        output.append(chat_message({**source, "content": pending}))
    return output


def request_messages(messages, instruction, recorded_count):
    if not isinstance(messages, list) or blob_count(messages) or blob_count(instruction):
        return []
    replay = [message for item in messages for message in chat_messages(item)]
    system = chat_message({"role": "system", "content": instruction}) if (
        isinstance(instruction, (str, list)) and instruction
    ) else None
    add_system = bool(system and not system_already_recorded(replay, system["content"]))
    if type(recorded_count) is int and recorded_count > len(messages) + int(add_system):
        return []
    if add_system:
        replay.insert(0, system)
    return replay


def model_request(start, raw_request):
    # A captured provider request defines what the model saw. Assembly is for split captures only.
    if raw_request is not None:
        request = dict(raw_request)
        if "model" in start:
            request.setdefault("model", start["model"])
        captured = raw_request
    else:
        config = object_value(start.get("model_config"))
        request = {**object_value(config.get("provider_defaults")), **object_value(config.get("parameters")),
                   **object_value(config.get("call_overrides"))}
        request.update({key: value for key, value in start.items() if key in REQUEST_FIELDS - {
            "toolset_ref", "model_config_ref", "toolset", "model_config", "structured_output", "request", "input",
            *SYSTEM_FIELDS,
        }})
        if isinstance(start.get("toolset"), list):
            request.setdefault("tools", start["toolset"])
        if isinstance(start.get("structured_output"), dict):
            request.setdefault("response_format", start["structured_output"])
        if not isinstance(request.get("messages"), list) and isinstance(start.get("input"), list):
            request["messages"] = start["input"]
        captured = start
    instruction = next((captured[key] for key in SYSTEM_FIELDS if captured.get(key)), None)
    if isinstance(instruction, (str, list)):
        for key in SYSTEM_FIELDS:
            if captured.get(key) == instruction:
                request.pop(key, None)
    recorded_count = captured.get("messages_count", start.get("messages_count"))
    request["messages"] = request_messages(request.get("messages"), instruction, recorded_count)
    return request


def stream_response(data):
    """Assemble captured Chat Completions deltas in their recorded order."""
    stream = data.get("stream")
    chunks = stream if isinstance(stream, list) else object_value(stream).get("chunks", data.get("chunks"))
    if not isinstance(chunks, list):
        return None
    choices = {}
    for chunk in chunks:
        values = object_value(chunk).get("choices")
        if not isinstance(values, list):
            continue
        for item in values:
            choice = object_value(item)
            number = choice.get("index", 0)
            if not isinstance(number, int):
                continue
            current = choices.setdefault(number, {"content": [], "tools": {}, "finish_reason": None})
            delta = object_value(choice.get("delta"))
            if isinstance(text := delta.get("content"), str):
                current["content"].append(text)
            if choice.get("finish_reason"):
                current["finish_reason"] = choice["finish_reason"]
            if isinstance(tools := delta.get("tool_calls"), list):
                for tool in tools:
                    tool = object_value(tool)
                    if not isinstance(index := tool.get("index", 0), int):
                        continue
                    captured = current["tools"].setdefault(index, {"id": "", "name": "", "arguments": []})
                    function = object_value(tool.get("function"))
                    for key, value in (("id", tool.get("id")), ("name", function.get("name"))):
                        if isinstance(value, str):
                            captured[key] = value
                    if isinstance(arguments := function.get("arguments"), str):
                        captured["arguments"].append(arguments)
    if not choices:
        return None
    responses = []
    for number, current in sorted(choices.items()):
        message = {"role": "assistant", "content": "".join(current["content"]) or None}
        if current["tools"]:
            message["tool_calls"] = [{"id": tool["id"], "type": "function", "function": {
                "name": tool["name"], "arguments": "".join(tool["arguments"]),
            }} for _, tool in sorted(current["tools"].items())]
        responses.append({"index": number, "message": message, "finish_reason": current["finish_reason"]})
    return {"choices": responses}


def gdeclaw_replay(source, call):
    with read_gdeclaw(source) as reader:
        start, end, provenance = {}, {}, []
        start_number = end_number = terminal_start = None
        for number in call["records"]:
            kind = reader.records[number - 1]["type"]
            if kind == "model.call.started":
                start_number = number
            elif kind in {"model.call.completed", "model.call.failed", "model.call.error", "model.call.timeout",
                          "model.call.cancelled"}:
                end_number, terminal_start = number, start_number
        if request_number := terminal_start or start_number:
            record, provenance = reader.event(request_number)
            start = object_value(record.get("data"))
        if end_number is not None:
            record, _ = reader.event(end_number)
            end = object_value(record.get("data"))

    raw_request = next((start[key] for key in ("request", "input")
                        if isinstance(start.get(key), dict) and isinstance(start[key].get("messages"), list)), None)
    captured = raw_request if raw_request is not None else start
    request = model_request(start, raw_request)
    partial = bool(blob_count(captured)) or not request["messages"]
    mode = "partial" if partial else "captured" if raw_request is not None and not any(
        link.get("match") == "template" for link in provenance
    ) else "reconstructed"
    return payload(request), payload(captured), payload(end), mode
