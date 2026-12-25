"""Source-neutral selection of recorded calls. Model settings stay in the Playground API."""

import json
from dataclasses import dataclass, field

from .diagnostic_content import decoded, model_choice, payload
from .execution_model import execution_trace
from .models import trajectory_format
from .registry import reader_for


def system_text(content):
    if isinstance(content, list) and len(content) == 1:
        part = content[0]
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            return part["text"]
    return content


def system_already_recorded(messages, content):
    content = system_text(content)
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"system", "developer"}:
            break
        if message["role"] == "system" and system_text(message.get("content")) == content:
            return True
    return False


def output_fields(message):
    if not isinstance(message, dict):
        return {}
    return {key: message[key] for key in ("content", "tool_calls", "function_call", "refusal")
            if key in message}


@dataclass(frozen=True, slots=True)
class ReplayCapture:
    request: dict
    output: dict | None
    mode: str = "captured"
    has_packet: bool = True
    details: dict = field(default_factory=dict)


class MissingReplayRequest(LookupError):
    """A selected call has no replayable request."""


class ReplaySource:
    """The default source accepts only chat requests captured on LLM calls."""

    hydrate = True
    allow_task_fallback = True

    def __init__(self, data):
        self.data = data
        self.format_id = trajectory_format(data)

    def selectable(self, call):
        if call["kind"] != "LLM":
            return False
        request = decoded(call["input"])
        return isinstance(request, dict) and isinstance(request.get("messages"), list)

    def select_call(self, facts, span_id):
        calls, selected = [], None
        for number, call in enumerate(facts.as_view()["calls"], 1):
            if not self.selectable(call):
                continue
            calls.append({"id": call["span_id"], "label": f"#{number} {call['title']}"})
            if span_id is None or span_id == call["span_id"]:
                selected = call
        if selected is None and span_id is not None:
            raise MissingReplayRequest
        return calls, selected

    def select(self, span_id):
        facts = execution_trace(self.data, hydrate=self.hydrate)
        calls, selected = self.select_call(facts, span_id)
        if selected is None:
            return calls, None, None
        return calls, selected["span_id"], self.capture(selected, facts)

    def capture(self, call, facts):
        return ReplayCapture(decoded(call["input"]), self.output(call),
                             details={"finish_reason": call.get("finish_reason")})

    def output_message(self, value):
        if isinstance(value, dict):
            return output_fields(model_choice(value).get("message", value.get("message", value)))
        return {}

    def output(self, call):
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
        return {"body": body, "is_json": is_json, "format": self.format_id,
                "message": self.output_message(value) or {"content": value}}

    def request_packet(self, span, fields):
        if span.as_call()["kind"] == "LLM":
            request = span.input
            if isinstance(request, dict) and isinstance(request.get("messages"), list):
                return payload({k: v for k, v in request.items() if k in fields or k in ("model", "stream")})
        return None

    def packet(self, span_id, direction, fields):
        if direction == "request":
            for span in execution_trace(self.data).spans:
                if span.span_id == span_id:
                    return self.request_packet(span, fields), "captured-request.json"
        return None, None

    def fallback_messages(self):
        messages = []
        # A nonlinear capture can contain display-only locators. Never send these as prompts.
        for message in (() if self.data.get("linear_error") else self.data["messages"]):
            if message["role"] not in {"system", "developer", "user"}:
                break
            if message["content"].strip():
                messages.append({"role": message["role"], "content": message["content"]})
        task = self.data.get("task_description", "")
        if not messages and self.allow_task_fallback and self.format_id != "messages" and task.strip():
            messages.append({"role": "user", "content": task})
        return messages


def replay_source(data):
    adapter = reader_for(data)
    if adapter and adapter.replay:
        return adapter.replay(data)
    return ReplaySource(data)
