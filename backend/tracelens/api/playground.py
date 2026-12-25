"""Prepare recorded chat inputs and run a single Playground model request."""

import asyncio
import json
from time import monotonic
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, ValidationError

from tracelens.trajectories.adapters.deepagent import content_text
from tracelens.trajectories.diagnostic_content import decoded, model_choice, payload as safe_payload
from tracelens.trajectories.execution_model import execution_trace, execution_view
from tracelens.trajectories.models import trajectory_format
from tracelens.trajectories.gdeclaw_replay import chat_message, gdeclaw_replay, stream_response
from tracelens.trajectories.replay import system_already_recorded
from tracelens.model_runtime.errors import MODEL_HTTP_HINTS
from tracelens.model_runtime.request_parameters import chat_parameters
from tracelens.model_runtime.streaming import StreamError, attach_async_streaming
from tracelens.observability import log_event, log_scope
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.headers import merge_headers
from tracelens.contracts import Contract
from tracelens.trajectories.adapters.otel_genai import INPUT, SYSTEM, _parts
from .records import json_packet


OTEL_REQUEST_FIELDS = ("temperature", "top_p", "max_tokens", "max_completion_tokens", "frequency_penalty",
                       "presence_penalty", "seed", "reasoning_effort", "parallel_tool_calls")
OTEL_PACKET_ATTRIBUTES = {
    SYSTEM, INPUT, "gen_ai.tool.definitions", "gen_ai.request.model", "gen_ai.request.stop_sequences",
    *("gen_ai.request." + field for field in OTEL_REQUEST_FIELDS),
}


class PlaygroundMessage(Contract):
    role: Literal["system", "developer", "user", "assistant", "tool", "function"]
    content: str | list[dict] | None = None
    name: str | None = None
    tool_calls: list[dict] | None = None
    tool_call_id: str | None = None
    function_call: dict | None = None
    refusal: str | None = None
    reasoning_content: str | None = None


class PlaygroundParameters(Contract):
    messages: list[PlaygroundMessage] = Field(min_length=1, max_length=20000)
    tools: list[dict] | None = None
    tool_choice: str | dict | None = None
    functions: list[dict] | None = None
    function_call: str | dict | None = None
    parallel_tool_calls: bool | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    max_tokens: int | None = Field(default=None, ge=1, le=131072)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=131072)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    seed: int | None = None
    stop: str | list[str] | None = None
    response_format: dict | None = None
    reasoning_effort: str | None = None


class PlaygroundRun(Contract):
    model_connection_id: str = Field(min_length=1, max_length=100)
    parameters: PlaygroundParameters


def validation_detail(errors):
    """Point to the rejected field, never echo a user message or provider secret."""
    error = errors[0]
    path = ""
    for field in error["loc"]:
        if field in ("body", "parameters"):
            continue
        if isinstance(field, int):
            path += f"[{field}]"
        elif field in {*PlaygroundParameters.model_fields, *PlaygroundMessage.model_fields, "model_connection_id",
                       "model", "stream", "stream_options", "headers", "api_key", "base_url"}:
            path += ("." if path else "") + field
        else:
            break
    if path == "model_connection_id":
        return "请选择 Playground 模型。"
    if path in {"model", "stream", "stream_options", "headers", "api_key", "base_url"}:
        return f"{path} 由所选模型连接和工作台管理，请从请求中移除。"
    if error["type"] == "extra_forbidden":
        return f"{path or '请求'} 中包含不支持的字段，请检查 JSON。"
    hint = {
        "temperature": "请填写 0 至 2 的数值", "top_p": "请填写 0 至 1 的数值",
        "max_tokens": "请填写 1 至 131072 的整数", "max_completion_tokens": "请填写 1 至 131072 的整数",
        "presence_penalty": "请填写 -2 至 2 的数值", "frequency_penalty": "请填写 -2 至 2 的数值",
        "messages": "请提供 1 至 20000 条消息", "role": "请填写有效的消息角色",
        "content": "请提供文本或内容块数组",
    }.get(path.split(".")[-1], "请检查字段类型和取值")
    return f"{path or '请求参数'} 格式有误，{hint}。"


def captured_parameters(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("messages"), list) or not raw["messages"]:
        return None
    # Provider endpoint, credentials, streaming and other transport options belong to the workbench.
    body = {key: raw[key] for key in PlaygroundParameters.model_fields if key in raw and key != "messages"}
    messages = []
    for item in raw["messages"]:
        if not isinstance(item, dict):
            return None
        try:
            message = PlaygroundMessage.model_validate(
                {key: item[key] for key in PlaygroundMessage.model_fields if key in item}
            )
        except ValidationError:
            return None
        messages.append(message.model_dump(exclude_none=True))
    # Keep the captured request usable even when its provider logged incompatible sampling options.
    for key, value in list(body.items()):
        try:
            PlaygroundParameters.model_validate({"messages": [messages[0]], key: value})
        except ValidationError:
            body.pop(key)
    if body.get("max_completion_tokens") is not None:
        body.pop("max_tokens", None)
    return {"messages": messages, **{key: value for key, value in body.items() if value is not None}}


def otel_chat_message(message):
    if "parts" not in message:
        return [message]
    role = message["role"]
    text, calls, items = [], [], []

    def flush():
        if text or calls:
            item = {"role": role, "content": "\n".join(text) if text else None}
            if calls:
                item["tool_calls"] = list(calls)
            if message.get("name"):
                item["name"] = message["name"]
            items.append(item)
            text.clear()
            calls.clear()

    for part in message["parts"]:
        if part.get("type") == "text":
            text.append(part["content"])
        elif part.get("type") == "tool_call":
            if not part.get("id"):
                raise ValueError("missing tool call id")
            calls.append({"id": part["id"], "type": "function", "function": {
                "name": part["name"], "arguments": content_text(part.get("arguments")),
            }})
        elif part.get("type") == "tool_call_response":
            if not part.get("id"):
                raise ValueError("missing tool response id")
            flush()
            items.append({"role": "tool", "tool_call_id": part["id"], "content": content_text(part.get("response"))})
    flush()
    if not items:
        items.append({"role": role, "content": message.get("content", "")})
    if len(items) == 1:
        for key in ("tool_call_id", "tool_calls", "function_call", "refusal", "reasoning_content"):
            if key in message:
                items[0].setdefault(key, message[key])
    return items


def otel_request(attrs):
    inputs = decoded(attrs.get(INPUT))
    if not isinstance(inputs, list) or not inputs:
        return None
    messages = [item for message in inputs for item in otel_chat_message(message)]
    if SYSTEM in attrs:
        instructions = _parts(decoded(attrs[SYSTEM]))
        if instructions and not system_already_recorded(messages, instructions):
            messages.insert(0, {"role": "system", "content": instructions})
    request = {"messages": messages}
    if isinstance(definitions := decoded(attrs.get("gen_ai.tool.definitions")), list):
        tools = []
        for item in definitions:
            if not isinstance(item, dict) or item.get("type", "function") != "function":
                continue
            function = item.get("function", item)
            if isinstance(function, dict) and isinstance(function.get("name"), str):
                tools.append({"type": "function", "function": {
                    key: function[key] for key in ("name", "description", "parameters", "strict") if key in function
                }})
        if tools:
            request["tools"] = tools
    for field in OTEL_REQUEST_FIELDS:
        if (name := "gen_ai.request." + field) in attrs:
            request[field] = attrs[name]
    if "gen_ai.request.stop_sequences" in attrs:
        request["stop"] = decoded(attrs["gen_ai.request.stop_sequences"])
    return request


def output_fields(message):
    if not isinstance(message, dict):
        return {}
    return {key: message[key] for key in ("content", "tool_calls", "function_call", "refusal")
            if key in message}


def capture_info(raw, parameters, mode, has_packet=True):
    unsupported = set(raw) - set(parameters or {}) - {"messages", "model", "stream"}
    unsupported = {key for key in unsupported if raw[key] is not None}
    for item in raw.get("messages") or []:
        if isinstance(item, dict):
            unsupported.update("messages[]." + key for key in item if key not in PlaygroundMessage.model_fields)
    return {"mode": mode if parameters else "partial", "unsupported": sorted(unsupported),
            "request_packet": has_packet}


def captured_output(call, is_otel, format_id):
    raw = call["output"]
    if raw is None:
        return None
    body = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, indent=2)
    if not body.strip():
        return None
    try:
        value = json.loads(body)
        is_json = True
    except ValueError:
        value = body
        is_json = False
    message = {}
    if is_otel and value == []:
        message = {"content": None}
    elif is_otel and isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        # A multi-candidate capture has no selected answer. Keep the entire list
        # in the comparison and the full packet rather than choosing a candidate.
        try:
            message = output_fields(otel_chat_message(value[0])[0])
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
    elif isinstance(value, dict):
        message = output_fields(model_choice(value).get("message", value.get("message", value)))
    return {"body": body, "is_json": is_json, "format": format_id,
            "message": message or {"content": value}}


def gdeclaw_call(trace, span_id):
    calls = [(number, call) for number, call in enumerate(execution_view(trace["data"], hydrate=False)["calls"], 1)
             if call.get("has_request")]
    selected = next((call for _, call in calls if call["span_id"] == span_id), None) if span_id else (
        calls[-1][1] if calls else None
    )
    if span_id and selected is None:
        raise HTTPException(404, "此调用没有可直接带入的模型请求。")
    return calls, selected


def output_preview(message, limit=64000):
    """Bound a long archive response without replacing its prose with serialized JSON."""
    content = message.get("content")
    rendered = content if isinstance(content, str) and len(message) == 1 else json.dumps(message, ensure_ascii=False)
    if len(rendered) <= limit:
        return message, False
    if isinstance(content, list):
        content = "\n".join(part["text"] for part in content
                            if isinstance(part, dict) and part.get("type") == "text"
                            and isinstance(part.get("text"), str))
    preview = {}
    for field, text in (("content", content), ("refusal", message.get("refusal")), ("error", message.get("error"))):
        if isinstance(text, dict) and field == "error":
            text = text.get("message")
        if isinstance(text, str) and text and limit > 0:
            preview[field] = text[:limit]
            limit -= len(preview[field])
    return preview, True


def prepare_gdeclaw(trace, span_id):
    calls, selected = gdeclaw_call(trace, span_id)
    if selected is None:
        return None
    request, original, terminal, mode = gdeclaw_replay(trace["data"]["gdeclaw"], selected)
    parameters = captured_parameters(request)
    response = terminal.get("response", terminal.get("output"))
    from_stream = stream_response(terminal) if response is None else None
    response = from_stream if from_stream is not None else response
    choice = model_choice(response) if isinstance(response, dict) else {}
    message = choice.get("message", response.get("message", response)) if isinstance(response, dict) else None
    output = output_fields(chat_message(message)) or ({"content": response} if response is not None else {})
    if terminal.get("error"):
        output["error"] = terminal["error"]
    preview, partial = output_preview(output)
    model = request.get("model")
    return {
        "title": trace["title"],
        "calls": [{"id": call["span_id"], "label": f"#{number} {call['title']}"} for number, call in calls],
        "selected_span": selected["span_id"], "parameters": parameters or {"messages": []},
        "capture": {**capture_info(request, parameters, mode, bool(original)),
                    "original_model": model if isinstance(model, str) else None},
        "original_output": {"body": "", "is_json": True, "format": "gdeclaw", "message": preview,
                            "partial": partial, "reconstructed": from_stream is not None,
                            "finish_reason": choice.get("finish_reason") or (
                                message.get("finished_reason") if isinstance(message, dict) else None)}
        if terminal else None,
    }


def trace_request(trace, span_id):
    data = trace["data"]
    if data.get("gdeclaw"):
        source = prepare_gdeclaw(trace, span_id)
        if source:
            return source
    is_otel = bool(data.get("otel"))
    calls = []
    chosen = None
    facts = execution_trace(data, hydrate=True)
    otel_attrs = {s.span_id: s.attributes for s in facts.spans} if is_otel else {}
    for number, call in enumerate(facts.as_view()["calls"], 1):
        if is_otel:
            raw = otel_attrs[call["span_id"]]
            if not call["has_request"]:
                continue
        elif call["kind"] == "LLM":
            raw = decoded(call["input"])
            if not isinstance(raw, dict) or not isinstance(raw.get("messages"), list):
                continue
        else:
            continue
        calls.append({"id": call["span_id"], "label": f"#{number} {call['title']}"})
        if span_id is None or span_id == call["span_id"]:
            chosen = (call, raw)
    if span_id is not None and chosen is None:
        raise HTTPException(404, "此调用没有可直接带入的模型请求。")
    if chosen:
        call, raw = chosen
        try:
            request = (otel_request(raw) or {"messages": []}) if is_otel else raw
        except (ValueError, KeyError, TypeError, AttributeError):
            # Keep the selected call addressable even if some parts cannot be replayed.
            request = {"messages": []}
        parameters = captured_parameters(request)
        capture = capture_info(request, parameters, "reconstructed" if is_otel else "captured")
        if is_otel and isinstance(raw.get("gen_ai.request.model"), str):
            capture["original_model"] = raw["gen_ai.request.model"]
        capture["finish_reason"] = call.get("finish_reason")
        return {"title": trace["title"], "calls": calls, "selected_span": call["span_id"],
                "parameters": parameters or {"messages": []}, "capture": capture,
                "original_output": captured_output(call, is_otel, trajectory_format(data))}
    fallback = []
    # Nonlinear OTLP traces may have only display locators, never model prompts.
    for message in (() if data.get("linear_error") else data["messages"]):
        if message["role"] not in {"system", "developer", "user"}:
            break
        if message["content"].strip():
            fallback.append({"role": message["role"], "content": message["content"]})
    if not fallback and (data.get("deepagent") or data.get("gdeclaw") or data.get("adapter_source")) and data.get("task_description", "").strip():
        fallback.append({"role": "user", "content": data["task_description"]})
    return {"title": trace["title"], "calls": calls, "selected_span": None,
            "parameters": {"messages": fallback}, "original_output": None}


def effective_request(connection, parameters):
    """Preview and execution share the same merge order, limits and transport settings."""
    if parameters.max_tokens is not None and parameters.max_completion_tokens is not None:
        raise HTTPException(422, "max_tokens 和 max_completion_tokens 只能填写其中一项。")
    for index, message in enumerate(parameters.messages):
        if message.role == "tool" and not (message.tool_call_id or "").strip():
            raise HTTPException(422, f"messages[{index}] 缺少工具调用 ID，请补充 tool_call_id。")
        if message.content is None and not (message.tool_calls or message.function_call or message.refusal):
            raise HTTPException(422, f"messages[{index}] 缺少 content 或工具调用。")
    if not any((message.content.strip() if isinstance(message.content, str) else message.content)
               or message.tool_calls or message.function_call or message.refusal for message in parameters.messages):
        raise HTTPException(422, "请至少填写一条有内容的消息。")
    last = parameters.messages[-1]
    if last.role == "user" and not (last.content.strip() if isinstance(last.content, str) else last.content):
        raise HTTPException(422, "请填写最后一条用户消息。")
    payload = {**connection["request_parameters"], **parameters.model_dump(exclude_none=True)}
    if "max_tokens" not in payload and "max_completion_tokens" not in payload:
        payload["max_tokens"] = 2048
    return chat_parameters({**payload, "model": connection["model"]}, stream=connection["stream"])


async def run_model(connection, effective, settings):
    headers = merge_headers({"Authorization": "Bearer " + (connection["api_key"] or "EMPTY")}, connection["headers"],
                            stream=effective["stream"])
    url = connection["base_url"].rstrip("/").removesuffix("/chat/completions") + "/chat/completions"
    started = monotonic()
    try:
        async with httpx.AsyncClient(timeout=settings.timeout, trust_env=False, follow_redirects=False) as client:
            if effective["stream"]:
                attach_async_streaming(client, keep_raw=True)
            ModelSlots.for_settings(settings).attach_async(client, operation="playground", model=connection["model"],
                                                          wait_on_rate_limit=False)
            response = await client.post(url, headers=headers, json=effective)
    except StreamError as exc:
        log_event("model.response_rejected", level="WARNING", operation="playground", error_code=exc.code)
        raise HTTPException(502, str(exc)) from None
    except httpx.TimeoutException:
        raise HTTPException(504, "模型服务响应超时，请稍后重试。") from None
    except (httpx.RequestError, httpx.InvalidURL, ValueError):
        raise HTTPException(502, "无法连接模型服务，请检查 Playground 模型配置。") from None
    if not response.is_success:
        hint = MODEL_HTTP_HINTS.get(response.status_code, "请检查所选模型和服务状态。")
        raise HTTPException(502, f"模型服务返回 HTTP {response.status_code}。{hint}")
    try:
        result = response.json()
        choice = result["choices"][0]
        message = choice["message"]
        output = output_fields(message)
        finish = choice.get("finish_reason")
        if not output or (finish is not None and not isinstance(finish, str)):
            raise ValueError
        if finish not in {"content_filter", "length"} and not any(output.values()):
            log_event("model.response_rejected", level="WARNING", operation="playground", error_code="empty")
            raise HTTPException(502, "模型服务返回了空消息，请检查模型配置或稍后重试。")
    except (ValueError, KeyError, IndexError, TypeError):
        log_event("model.response_rejected", level="WARNING", operation="playground", error_code="format")
        raise HTTPException(502, "模型服务未返回可读取的 Chat Completions 响应。") from None
    usage = result.get("usage") or {}
    counts = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
              if isinstance(usage, dict) and type(usage.get(key)) is int}
    if "prompt_tokens" in counts and "completion_tokens" in counts:
        counts.setdefault("total_tokens", counts["prompt_tokens"] + counts["completion_tokens"])
    return {"model": connection["model"], "duration_seconds": round(monotonic() - started, 2),
            "finish_reason": finish, "message": output, "raw_response": response.extensions.get("sse_text") or response.text,
            "effective_parameters": safe_payload(effective),
            "usage": counts}


def captured_request_packet(data, span_id):
    span = next((s for s in execution_trace(data).spans if s.span_id == span_id), None)
    if not span:
        return None
    if data.get("otel"):
        attrs = span.attributes
        if INPUT not in attrs:
            return None
        return safe_payload({k: decoded(v) for k, v in attrs.items() if k in OTEL_PACKET_ATTRIBUTES})
    if span.as_call()["kind"] == "LLM":
        request = span.input
        if isinstance(request, dict) and isinstance(request.get("messages"), list):
            return safe_payload({k: v for k, v in request.items()
                                 if k in PlaygroundParameters.model_fields or k in ("model", "stream")})
    return None


def attach_playground_routes(app, store, settings):
    router = APIRouter(prefix="/api/playground")

    @router.get("/traces/{trace_id}")
    def prepare(trace_id: str, span_id: str | None = Query(default=None, max_length=500)):
        trace = store.trace(trace_id, with_archive=True)
        if trace is None:
            raise HTTPException(404, "轨迹不存在。")
        try:
            return trace_request(trace, span_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("/traces/{trace_id}/packet")
    def packet(trace_id: str, span_id: str, direction: Literal["request", "output"],
               offset: int = Query(0, ge=0), download: bool = False):
        trace = store.trace(trace_id, with_archive=True)
        if not trace:
            raise HTTPException(404, "轨迹不存在。")
        try:
            if source := trace["data"].get("gdeclaw"):
                _, call = gdeclaw_call(trace, span_id)
                _, request, output, _ = gdeclaw_replay(source, call)
                data = request if direction == "request" else output
                filename = f"gdeclaw-{direction}.json"
            else:
                data = captured_request_packet(trace["data"], span_id) if direction == "request" else None
                filename = "captured-request.json"
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if not data:
            raise HTTPException(404, "此调用没有采集对应报文。")
        return json_packet(data, filename, offset=offset, download=download)

    def resolve(body):
        connection = store.model_connections.get(body.model_connection_id, "playground")
        if connection is None:
            raise HTTPException(404, "所选 Playground 模型不存在，请重新选择。")
        return connection, effective_request(connection, body.parameters)

    @router.post("/preview")
    def preview(body: PlaygroundRun):
        _, effective = resolve(body)
        return {"effective_parameters": safe_payload(effective)}

    @router.post("/run")
    async def run(body: PlaygroundRun, request: Request):
        connection, effective = resolve(body)
        with log_scope(connection_id=body.model_connection_id):
            task = asyncio.create_task(run_model(connection, effective, settings))
            try:
                while not task.done():
                    await asyncio.wait({task}, timeout=0.25)
                    if not task.done() and await request.is_disconnected():
                        raise HTTPException(499, "客户端已停止等待。")
                return task.result()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    app.include_router(router)
