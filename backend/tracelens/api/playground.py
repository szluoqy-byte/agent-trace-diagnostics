"""Prepare recorded chat inputs and run a single Playground model request."""

import asyncio
from time import monotonic
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, ValidationError

from tracelens.contracts import Contract
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.errors import MODEL_HTTP_HINTS
from tracelens.model_runtime.headers import merge_headers
from tracelens.model_runtime.http import async_model_http_client
from tracelens.model_runtime.request_parameters import chat_parameters
from tracelens.model_runtime.streaming import StreamError, attach_async_streaming
from tracelens.observability import log_event, log_scope
from tracelens.trajectories.diagnostic_content import payload as safe_payload
from tracelens.trajectories.replay import MissingReplayRequest, output_fields, replay_source

from .records import json_packet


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


def capture_info(raw, parameters, mode, has_packet=True):
    unsupported = set(raw) - set(parameters or {}) - {"messages", "model", "stream"}
    unsupported = {key for key in unsupported if raw[key] is not None}
    for item in raw.get("messages") or []:
        if isinstance(item, dict):
            unsupported.update("messages[]." + key for key in item if key not in PlaygroundMessage.model_fields)
    return {"mode": mode if parameters else "partial", "unsupported": sorted(unsupported),
            "request_packet": has_packet}


def trace_request(trace, span_id):
    source = replay_source(trace["data"])
    calls, selected, capture = source.select(span_id)
    result = {"title": trace["title"], "calls": calls, "selected_span": selected}
    if capture is None:
        return {**result, "parameters": {"messages": source.fallback_messages()}, "original_output": None}
    parameters = captured_parameters(capture.request)
    info = capture_info(capture.request, parameters, capture.mode, capture.has_packet)
    return {**result, "parameters": parameters or {"messages": []},
            "capture": {**info, **capture.details}, "original_output": capture.output}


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
        async with async_model_http_client(timeout=settings.timeout, trust_env=False, follow_redirects=False) as client:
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


def attach_playground_routes(app, store, settings):
    router = APIRouter(prefix="/api/playground")

    @router.get("/traces/{trace_id}")
    def prepare(trace_id: str, span_id: str | None = Query(default=None, max_length=500)):
        trace = store.trace(trace_id, with_archive=True)
        if trace is None:
            raise HTTPException(404, "轨迹不存在。")
        try:
            return trace_request(trace, span_id)
        except MissingReplayRequest:
            raise HTTPException(404, "此调用没有可直接带入的模型请求。") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("/traces/{trace_id}/packet")
    def packet(trace_id: str, span_id: str, direction: Literal["request", "output"],
               offset: int = Query(0, ge=0), download: bool = False):
        trace = store.trace(trace_id, with_archive=True)
        if not trace:
            raise HTTPException(404, "轨迹不存在。")
        try:
            source = replay_source(trace["data"])
            data, filename = source.packet(span_id, direction, PlaygroundParameters.model_fields)
        except MissingReplayRequest:
            raise HTTPException(404, "此调用没有可直接带入的模型请求。") from None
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
