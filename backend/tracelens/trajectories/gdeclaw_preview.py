"""Small, read-only workbench excerpts. These never supply diagnosis or replay inputs."""

import json

from .adapters.deepagent import decoded, payload
from .adapters.gdeclaw import blob_count, object_value
from .adapters.gdeclaw_blobs import ArchiveBodyLimit
from .gdeclaw_reader import read_gdeclaw
from .gdeclaw_view import build_gdeclaw_view


LIMIT = 2400
FIELDS = {"input", "arguments", "response", "output", "result", "message", "error",
          "structured_output", "execution", "decision", "summary", "reason", "messages_count"}


def display(value):
    if isinstance(value, str) and not value.lstrip().startswith(("{", "[")):
        return value
    value = payload(decoded(value))
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(
        object_value(part).get("role") or object_value(part).get("type") in ("text", "output_text", "tool_call", "tool_result")
        for part in value
    ):
        return "\n".join(filter(None, (display(part) for part in value)))
    if isinstance(value, dict):
        kind = value.get("type")
        if kind in ("text", "output_text") and isinstance(value.get("text"), str):
            return value["text"]
        if kind == "tool_call":
            return f'{value.get("name") or "工具"}\n{display(value.get("input"))}'
        if kind == "tool_result" and "output" in value:
            return display(value["output"])
        if "content" in value and ("role" in value or "finished_reason" in value):
            return display(value.get("content") or value.get("structured_output") or value.get("error"))
    return json.dumps(value, ensure_ascii=False, indent=2)


def message_tail(reader, number):
    event, links = reader.event(number, {"message"}, follow_messages=False, expand_blocks=False)
    message = object_value(object_value(event.get("data")).get("message"))
    blocks = message.get("content")
    if isinstance(blocks, list) and message.get("role") == "assistant":
        def boundary(block):
            return blob_count(block) or object_value(block).get("type") in ("tool_call", "tool_result")

        if reader.resolver:
            blocks, extra = reader.resolver.expand(blocks, stop_at=boundary)
            links.extend(extra)
        last = next((i for i in reversed(range(len(blocks))) if boundary(blocks[i])), -1)
        message = {**message, "content": blocks[last + 1:]}
    elif isinstance(blocks, list):
        event, links = reader.event(number, {"message"}, follow_messages=False)
        message = object_value(object_value(event.get("data")).get("message"))
    return message, any(link["status"] != "resolved" for link in links)


def linked_reply(reader, number):
    raw = reader.raw(number)
    record, _ = reader.event(number, {"messages"}, follow_messages=False, expand_blocks=False, record=raw)
    refs = object_value(record.get("data")).get("messages")
    if not isinstance(refs, list) or not refs:
        return None
    ref = object_value(refs[-1]).get("message_event_id")
    if not isinstance(ref, str) or not ref:
        return None
    matches = reader.earlier_messages(raw, ref, number)
    if len(matches) != 1:
        return None
    message, missing = message_tail(reader, matches[0])
    if (message.get("role") == "assistant" and not message.get("tool_calls")
            and not missing and not blob_count(message) and (message.get("content") or message.get("structured_output"))):
        return reader.order[matches[0]], message
    return None


def call_preview(data, span_id):
    source = data.get("gdeclaw")
    if not source or not source.get("archive"):
        return None
    calls = build_gdeclaw_view(data, hydrate=False)["calls"]
    call = next((item for item in calls if item["span_id"] == span_id), None)
    if not call:
        return None
    sections = []
    partial = False

    def add(label, value, step):
        nonlocal partial
        if value is None:
            return
        if len(sections) >= 8:
            partial = True
            return
        if blob_count(value):
            partial = True
            return
        text = display(value).strip()
        if not text:
            return
        truncated = len(text) > LIMIT
        if truncated:
            text = text[:1600] + "\n…\n" + text[-800:]
        sections.append({"label": label, "text": text, "step": step, "truncated": truncated})

    with read_gdeclaw(source) as reader:
        for number in call["records"]:
            step = reader.order[number]
            kind = reader.records[number - 1]["type"]
            try:
                if kind == "message.observed":
                    message, missing = message_tail(reader, number)
                    partial |= missing
                    add("本轮回复" if message.get("role") == "assistant" else "消息内容", message, step)
                    continue
                fields = {"messages_count"} if kind == "model.call.started" else FIELDS
                event, links = reader.event(number, fields, follow_messages=False)
                partial |= any(link["status"] != "resolved" for link in links)
                body = object_value(event.get("data"))
                if kind == "model.call.started":
                    if type(body.get("messages_count")) is int:
                        add("请求上下文", f'{body["messages_count"]} 条消息', step)
                    continue
                if kind.startswith("tool."):
                    add("工具入参", body.get("input", body.get("arguments")), step)
                if kind == "trace.started":
                    add("任务输入", body.get("input"), step)
                for key, label in (("error", "错误信息"), ("decision", "审批决定"), ("reason", "原因"), ("summary", "摘要")):
                    add(label, body.get(key), step)
                output = next((body[k] for k in ("output", "response", "result", "structured_output")
                               if body.get(k) is not None), None)
                if kind == "trace.completed" and (output in (None, "", [], {}) or not display(output).strip()):
                    if reply := linked_reply(reader, number):
                        add("末次回复", reply[1], reply[0])
                else:
                    label = {"LLM": "模型返回", "TOOL": "工具返回", "AGENT": "执行输出"}.get(call["kind"], "输出")
                    add(label, output, step)
            except ArchiveBodyLimit:
                partial = True
    return {"sections": sections, "partial": partial}
