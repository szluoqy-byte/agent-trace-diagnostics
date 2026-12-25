"""Decode and validate OTLP span fields shared by import, display, replay and evidence."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass

from ..diagnostic_content import chat_body, content_text, decoded
from ..models import OTelSource
from ..replay import system_already_recorded

INPUT = "gen_ai.input.messages"
OUTPUT = "gen_ai.output.messages"
SYSTEM = "gen_ai.system_instructions"
OPERATION = "gen_ai.operation.name"
MODEL_OPS = {"chat", "text_completion", "generate_content"}
TOOLS = "gen_ai.tool.definitions"
OTEL_REQUEST_FIELDS = ("temperature", "top_p", "max_tokens", "max_completion_tokens", "frequency_penalty",
                       "presence_penalty", "seed", "reasoning_effort", "parallel_tool_calls")
OTEL_PACKET_ATTRIBUTES = {
    SYSTEM, INPUT, "gen_ai.tool.definitions", "gen_ai.request.model", "gen_ai.request.stop_sequences",
    *("gen_ai.request." + field for field in OTEL_REQUEST_FIELDS),
}


def require_array(value, where):
    if not isinstance(value, list):
        raise ValueError(f"OTel {where} 必须是数组")
    return value


def _object(value, where):
    if not isinstance(value, dict):
        raise ValueError(f"OTel {where} 必须是对象")
    return value


def read_attributes(entries):
    result = {}
    for entry in require_array(entries, "attributes"):
        _object(entry, "attribute")
        key = entry.get("key")
        if not isinstance(key, str) or not key or key in result:
            raise ValueError("OTel attribute key 必须非空且不能重复")
        result[key] = _value(entry.get("value", {}))
    return result


def _value(value):
    _object(value, "AnyValue")
    if not value:
        return None
    if len(value) != 1:
        raise ValueError("OTel AnyValue 必须只包含一种类型")
    key, item = next(iter(value.items()))
    if key == "arrayValue":
        return [_value(v) for v in require_array(_object(item, key).get("values", []), key)]
    if key == "kvlistValue":
        return read_attributes(_object(item, key).get("values", []))
    if key in {"stringValue", "bytesValue"} and isinstance(item, str):
        return item
    if key == "boolValue" and type(item) is bool:
        return item
    if key == "intValue" and not isinstance(item, bool) and re.fullmatch(r"-?\d+", str(item)):
        return int(item)
    if key == "doubleValue" and type(item) in {int, float}:
        return item
    raise ValueError(f"OTel AnyValue 类型或值不合法：{key}")


def structured_value(value, field):
    # Older instrumentations encode the structured attribute as a JSON string.
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"OTel {field} 不是有效的 JSON 内容") from exc
    return value


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def parts_text(parts):
    text = []
    for part in require_array(parts, "message.parts"):
        _object(part, "message part")
        kind = part.get("type")
        if kind == "text" and isinstance(part.get("content"), str):
            text.append(part["content"])
        elif kind == "tool_call" and isinstance(part.get("name"), str):
            text.append(json_text({k: part.get(k) for k in ("type", "id", "name", "arguments")}))
        elif kind == "tool_call_response" and "response" in part:
            text.append(json_text({k: part[k] for k in ("type", "id", "name", "response", "is_error") if k in part}))
        else:
            # A text-only detector must not invent descriptions of media/opaque state.
            raise ValueError(f"OTel 暂不支持消息部分 {kind!r}，请提供文本及工具调用消息")
    return "\n".join(text)


def parse_messages(items, field):
    result = []
    for raw in items:
        _object(raw, field + " message")
        role = raw.get("role", "assistant" if field == OUTPUT else None)
        if not isinstance(role, str) or role not in {"user", "system", "assistant", "tool"}:
            raise ValueError(f"OTel 消息 role 不合法：{role!r}")
        if "parts" in raw:
            content = parts_text(raw["parts"])
        elif isinstance(raw.get("content"), str):
            content = raw["content"]
        elif role == "assistant" and raw.get("content") is None and any(
                raw.get(k) for k in ("tool_calls", "function_call", "refusal", "structured_output")):
            content = ""
        else:
            raise ValueError("OTel 消息需要 parts 数组或文本 content")
        # Some OTLP exporters retain OpenAI-style fields next to plain content.
        content = chat_body(raw, content)
        result.append({"role": role, "content": content, "name": str(raw.get("name") or "")})
    return result


def tool_results(message):
    if "parts" not in message:
        key = message.get("tool_call_id")
        if isinstance(key, str) and key:
            yield key, message["content"]
        return
    for part in message["parts"]:
        key = part.get("id")
        if part["type"] == "tool_call_response" and isinstance(key, str) and key and part["response"] is not None:
            yield key, part["response"]


def response_finish(attrs):
    reasons = attrs.get("gen_ai.response.finish_reasons")
    if isinstance(reasons, str) and reasons.lstrip().startswith("["):
        try:
            reasons = json.loads(reasons)
        except ValueError:
            return None
    if isinstance(reasons, list):
        return ", ".join(item for item in reasons if isinstance(item, str) and item) or None
    return reasons if isinstance(reasons, str) else None


def message_identity(message):
    # Match a history position, never globally remove repeated text.
    return message["role"], message["content"]


@dataclass
class Span:
    raw: dict
    resource: dict
    scope: dict
    location: str
    attrs: dict
    start: int
    end: int

    @property
    def id(self):
        return self.raw["spanId"].lower()

    @property
    def trace_id(self):
        return self.raw["traceId"].lower()

    @property
    def parent_id(self):
        return self.raw.get("parentSpanId", "").lower()

    def ref(self, attribute, index=None):
        return OTelSource(trace_id=self.trace_id, span_id=self.id, attribute=attribute, message_index=index)


def timestamp_ns(value, where="span startTimeUnixNano/endTimeUnixNano"):
    if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)) or not 0 < int(value) < 2**64:
        raise ValueError(f"OTel {where} 需要有效的纳秒时间")
    return int(value)


def _validate_ids(record, where):
    for key, width in (("traceId", 32), ("spanId", 16)):
        identifier = record.get(key)
        if (not isinstance(identifier, str) or not re.fullmatch(rf"[a-fA-F0-9]{{{width}}}", identifier)
                or int(identifier, 16) == 0):
            raise ValueError(f"OTel {where} {key} 必须为非零的 {width} 位十六进制字符串")


def _validate_events_and_links(raw):
    for event in require_array(raw.get("events", []), "events"):
        _object(event, "event")
        if not isinstance(event.get("name"), str) or not event["name"].strip():
            raise ValueError("OTel event.name 必须是非空字符串")
        if "timeUnixNano" in event:
            timestamp_ns(event["timeUnixNano"], "event.timeUnixNano")
        read_attributes(event.get("attributes", []))
    for link in require_array(raw.get("links", []), "links"):
        _validate_ids(_object(link, "link"), "link")
        read_attributes(link.get("attributes", []))


def read_spans(envelopes):
    groups = defaultdict(dict)
    for doc, envelope in enumerate(envelopes):
        for ri, resource in enumerate(require_array(envelope["resourceSpans"], "resourceSpans")):
            _object(resource, "resourceSpans item")
            resource_info = _object(resource.get("resource", {}), "resource")
            read_attributes(resource_info.get("attributes", []))
            for si, scope in enumerate(require_array(resource.get("scopeSpans", []), "scopeSpans")):
                _object(scope, "scopeSpans item")
                scope_info = _object(scope.get("scope", {}), "scope")
                read_attributes(scope_info.get("attributes", []))
                for pi, raw in enumerate(require_array(scope.get("spans", []), "spans")):
                    _object(raw, "span")
                    _validate_ids(raw, "span")
                    _validate_events_and_links(raw)
                    if "name" in raw and not isinstance(raw["name"], str):
                        raise ValueError("OTel span.name 必须是字符串")
                    if "kind" in raw and type(raw["kind"]) not in (str, int):
                        raise ValueError("OTel span.kind 必须是字符串或整数")
                    status = _object(raw.get("status", {}), "span.status")
                    if "code" in status and type(status["code"]) not in (str, int):
                        raise ValueError("OTel span.status.code 必须是字符串或整数")
                    start, end = timestamp_ns(raw.get("startTimeUnixNano")), timestamp_ns(raw.get("endTimeUnixNano"))
                    if end < start:
                        raise ValueError("OTel span 结束时间早于开始时间")
                    parent = raw.get("parentSpanId", "")
                    if not isinstance(parent, str) or (parent and not re.fullmatch(r"[a-fA-F0-9]{16}", parent)):
                        raise ValueError("OTel parentSpanId 必须是 16 位十六进制字符串")
                    span = Span(raw, resource_info, scope_info,
                                f"document[{doc}].resourceSpans[{ri}].scopeSpans[{si}].spans[{pi}]",
                                read_attributes(raw.get("attributes", [])), start, end)
                    previous = groups[span.trace_id].get(span.id)
                    if previous and (previous.raw != raw or previous.resource != resource_info or previous.scope != scope_info):
                        raise ValueError(f"OTel spanId {span.id} 存在冲突的重复记录")
                    groups[span.trace_id][span.id] = previous or span
                    if len(groups) > 50 or len(groups[span.trace_id]) > 20000:
                        raise ValueError("OTel 单次最多 50 条 trace，每条最多 20000 个 span")
    return groups


def wrapper_ids(edges):
    """Only a corroborating wrapper has a secondary OUTPUT, never a history snapshot."""
    return {edge.span_id for edge in edges if edge.field == OUTPUT and not edge.primary}


def projected_reply(raw):
    """Read a verified assistant OUTPUT edge without rewriting the captured packet."""
    if isinstance(raw, dict) and raw.get("role") in (None, "user"):
        return {**raw, "role": "assistant"}
    return raw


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
        instructions = parts_text(decoded(attrs[SYSTEM]))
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
