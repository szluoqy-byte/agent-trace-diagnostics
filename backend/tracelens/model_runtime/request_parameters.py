"""Apply workbench transport settings and validate Chat Completions parameters."""

import json


RESERVED_PARAMETERS = frozenset({
    "model", "messages", "input", "prompt", "stream", "stream_options", "n",
    "max_tokens", "max_completion_tokens", "response_format",
    "tools", "tool_choice", "parallel_tool_calls", "functions", "function_call",
    "api_key", "api_base", "base_url", "url", "headers", "extra_headers", "authorization",
    "extra_body", "extra_query", "timeout",
})


def chat_parameters(parameters: dict, *, stream: bool) -> dict:
    """Only the selected connection controls streaming, including during replay."""
    request = {**parameters, "stream": stream}
    request.pop("stream_options", None)
    if stream:
        request["stream_options"] = {"include_usage": True}
    return request


def sdk_parameters(parameters: dict, *, stream: bool) -> dict:
    # The HTTP adapter consumes SSE. Set the wire flag in extra_body so the
    # SDK still parses the assembled reply as a ChatCompletion, not an iterator.
    request = {k: v for k, v in parameters.items() if k not in {"stream", "stream_options"}}
    request["extra_body"] = chat_parameters(request.get("extra_body") or {}, stream=stream)
    return request


def validate_request_parameters(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("自定义请求参数须为 JSON 对象")
    if any(not key or key.strip() != key for key in value):
        raise ValueError("自定义请求参数名称不能为空或包含首尾空格")
    reserved = RESERVED_PARAMETERS.intersection(key.lower() for key in value)
    if reserved:
        raise ValueError("以下请求参数由工作台管理：" + "、".join(sorted(reserved)))
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("自定义请求参数须为有效的 JSON 对象") from None
    return value
