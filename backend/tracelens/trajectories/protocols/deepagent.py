"""Decode DeepAgent span fields for conversion, display and evidence selection."""

import json

from ..diagnostic_content import (
    chat_body,
    content_text,
    decoded,
    failed_finish,
    http_status,
    model_choice,
    obj,
    payload,
)


def chat_message(value):
    if not isinstance(value, dict) or value.get("role") not in ("system", "developer", "user", "assistant", "tool"):
        return None
    role = value["role"]
    content = chat_body(value, content_text(value.get("content")))
    return (role, content, content_text(value.get("name"))) if content else None


def present_value(value):
    return value is not None and value != "" and value != [] and value != {}


def span_kind(span, attributes):
    kind = str(span.get("ai_span_kind") or attributes.get("gen_ai.span.kind") or "SPAN").upper()
    if kind == "LLM":
        request = obj(span.get("span_input"))
        if request.get("tool_name") and "tool_params" in request and "messages" not in request:
            decision = obj(obj(span.get("span_output")).get("data"))
            if decision.get("action"):
                return "POLICY_CHECK"
    if kind in ("TOOL_GATEWAE", "TOOL_GATEWAY") and not (
        present_value(decoded(span.get("span_input"))) or present_value(decoded(span.get("span_output")))
    ):
        return "GATEWAY"
    return kind


def span_title(span, kind):
    name = span.get("span_name")
    display = span.get("span_display_name")
    labels = obj(display)
    if kind == "POLICY_CHECK":
        return f"工具策略检查 · {obj(span.get('span_input')).get('tool_name')}"
    if kind == "GATEWAY":
        return "工具网关"
    if kind == "API" and isinstance(name, str) and "/" in name:
        return "API 请求"
    for value in (labels.get("zh_CN"), labels.get("en_US"), display if not labels else None, name):
        if isinstance(value, str) and value.strip():
            return value
    return f"DeepAgent {kind}"


def span_error(attributes, output):
    error = obj(output.get("info")).get("error") or output.get("error")
    recorded = decoded(attributes.get("error"))
    if recorded in (None, "", False, "false"):
        return error or attributes.get("error.message")
    if recorded == output or recorded == error:
        return error or recorded
    return {"response": error, "recorded": recorded} if error else recorded


def error_signal(span, attributes, finish, error):
    return (str(span.get("status_code")).lower() in ("1", "2", "error", "failed", "timeout")
            or failed_finish(finish) or str(finish).lower() in ("aborted", "cancelled", "canceled", "timeout")
            or bool(error) or attributes.get("success") is False or (http_status(attributes) or 0) >= 400)


def file_metadata(request):
    files = request.get("file")
    if isinstance(files, dict):
        files = [files]
    if not isinstance(files, list):
        return []
    return [{key: item[key] for key in ("type", "name", "mime_type") if key in item}
            for item in files if isinstance(item, dict)]


def execution_payload(value):
    """Strip known capture envelopes, without removing matching keys from business data."""
    if not isinstance(value, dict):
        return value
    if "body" in value and ("header" in value or "headers" in value):
        body = payload(decoded(value["body"]))
        extra = {k: v for k, v in value.items() if k not in ("header", "headers", "body")}
        value = {**extra, "body": body} if extra else body
    if not isinstance(value, dict):
        return value
    result = {key: item for key, item in value.items() if key.lower() not in
              ("session_id", "sessionid", "token", "request_id", "header")}
    if "file" in result and isinstance(result["file"], (list, dict)):
        result["file"] = file_metadata(value)
    return result


def agent_request(request):
    if not isinstance(request, dict):
        return request
    result = {}
    seen = set()
    for key in ("message", "query", "task", "input", "context"):
        value = request.get(key)
        if present_value(value):
            identity = json.dumps(value, sort_keys=True, ensure_ascii=False)
            if identity not in seen:
                result[key] = value
                seen.add(identity)
    if files := file_metadata(request):
        result["files"] = files
    config = obj(request.get("deepagent_config"))
    for key in ("max_loop_iterations", "enable_compress"):
        if key in config:
            result[key] = config[key]
    if permission := obj(request.get("permission")).get("type"):
        result["permission_type"] = permission
    if set(result) == {"message"}:
        return result["message"]
    return result or None


def request_context(request):
    settings = {key: request[key] for key in ("model", "max_tokens", "max_completion_tokens", "tool_choice",
                "temperature", "top_p", "response_format", "parallel_tool_calls") if key in request}
    tools = request.get("tools")
    if isinstance(tools, list):
        settings["available_tools"] = [name for item in tools if (name := obj(obj(item).get("function")).get("name")
                                                                  or obj(item).get("name"))]
    return settings


def agent_parts(output):
    parts = decoded(output.get("parts"))
    return [part for part in parts if isinstance(part, dict)] if isinstance(parts, list) else []


def agent_text(raw_output):
    output = obj(raw_output)
    if isinstance(raw_output, str):
        return raw_output
    chunks = [part["text"] for part in agent_parts(output)
              if part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str)]
    for key in ("content", "output", "result", "structured_output", "refusal"):
        value = output.get(key)
        if not present_value(value):
            continue
        rendered = content_text(payload(value))
        if rendered not in chunks and rendered != "\n".join(chunks):
            chunks.append(f"[{key}] {rendered}" if chunks or key in ("structured_output", "refusal") else rendered)
    return "\n".join(chunks)


def task_prompt(span):
    request = decoded(span.get("span_input"))
    if isinstance(request, str):
        return request.strip()
    return next((value for key in ("message", "query", "task", "input")
                 if isinstance(value := obj(request).get(key), str) and value.strip()), "")


def finish_reason(kind, attributes, output):
    finish = attributes.get("gen_ai.agent.step.finish_reason")
    if kind == "LLM":
        return model_choice(output).get("finish_reason") or finish
    if kind == "AGENT":
        return obj(output.get("info")).get("finish") or next(
            (part["reason"] for part in reversed(agent_parts(output)) if part.get("type") == "step-finish" and part.get("reason")),
            finish)
    return finish


def call_scope(span, spans_by_id, kinds):
    parent_id = span.get("parent_id")
    visited = {span["span_id"]}
    in_step = False
    while parent_id in spans_by_id and parent_id not in visited:
        kind = kinds[parent_id]
        if kind == "AGENT":
            return parent_id, in_step
        in_step = in_step or kind == "STEP"
        visited.add(parent_id)
        parent_id = spans_by_id[parent_id].get("parent_id")
    return None, in_step
