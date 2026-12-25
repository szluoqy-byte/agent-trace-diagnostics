"""Shared AMS message/part projection. The two exporters have different outer envelopes."""

import json
import re
from contextlib import nullcontext
from dataclasses import dataclass, replace

from ..conversation_view import excerpt, output_excerpt, turn, turn_page
from ..diagnosis_sources import DiagnosisSource
from ..diagnostic_content import chat_body, failed_finish, payload, text
from ..execution_model import SourceRef, StepSource, captured_span, execution, portable_view
from ..models import AdapterSource, AgentIdentity, CapturedCall, Message, Trajectory
from ..quality_delivery import Delivery
from ..quality_evidence import QualitySource


def mapping(value):
    return value if isinstance(value, dict) else {}


def identifier(value):
    return value.strip() if isinstance(value, str) else ""


def timestamp(value):
    return value if type(value) is int and 0 < value < 10**15 else None


def output_messages(row):
    output = mapping(row.get("outputs")).get("output")
    if output is None:
        return []
    if not isinstance(output, list):
        raise ValueError("AMS outputs.output 必须是消息数组")
    for msg in output:
        if (not isinstance(msg, dict) or not isinstance(msg.get("parts"), list)
                or not all(isinstance(p, dict) for p in msg["parts"])
                or not identifier(mapping(msg.get("info")).get("id"))
                or msg["info"].get("role") not in ("user", "assistant", "system")):
            raise ValueError("AMS 消息缺少有效的 info.id、info.role 或 parts")
    return output


def session_id(row):
    sessions = {identifier(m["info"].get("session_id")) for m in output_messages(row)}
    sessions.add(identifier(mapping(row.get("outputs")).get("session_id")))
    sessions.discard("")
    if len(sessions) > 1:
        raise ValueError("AMS 单条节点记录包含多个底层会话，请按会话分别导出")
    return next(iter(sessions), "")


@dataclass(frozen=True)
class Entry:
    """One native message or a user prompt preserved only by the workflow wrapper."""
    record: int
    index: int | None
    info: dict
    parts: list

    @property
    def path(self):
        return "/inputs/message" if self.index is None else f"/outputs/output/{self.index}"

    @property
    def created(self):
        return timestamp(mapping(self.info.get("time")).get("created"))

    @property
    def content(self):
        return "\n".join(p["text"] for p in self.parts if p.get("type") == "text"
                         and isinstance(p.get("text"), str) and p["text"])


def record_order(records):
    # Preserve source addresses even when workflow updates are exported out of order.
    return sorted(enumerate(records, 1), key=lambda pair: (
        timestamp(pair[1].get("start_time")) or 0, pair[1].get("status") != "inited"))


def entries(records):
    # A later workflow snapshot can finish a tool that was still running in the first one.
    result = {}
    for number, row in record_order(records):
        for index, msg in enumerate(output_messages(row)):
            info = msg["info"]
            mid = identifier(info["id"])
            previous = result.get(mid)
            if previous and previous.info["role"] != info["role"]:
                raise ValueError("AMS 同一消息 ID 对应多个角色")
            result[mid] = Entry(number, index, info, msg["parts"])
    if not result:
        raise ValueError("AMS 未找到可分析的 outputs.output 消息，请导出包含执行过程的记录")
    return result


def clock(state, field):
    return timestamp(mapping(state.get("time")).get(field))


def tool_result(state):
    meta = mapping(state.get("metadata"))
    output = state.get("output")
    if output is None:
        output = meta.get("output")
    error = state.get("error")
    if error:
        output = {"error": error, **({"output": output} if output is not None else {})}
    code = meta.get("exit")
    exit_code = int(code) if re.fullmatch(r"-?[0-9]{1,10}", str(code)) else None
    status = identifier(state.get("status"))
    if (error or exit_code or status in {"failed", "error"} or mapping(output).get("error")
            or mapping(output).get("isError") is True or mapping(output).get("success") is False):
        status = "error"
    return output, status, exit_code


def tool_parts(entry):
    tools = []
    for index, part in enumerate(entry.parts):
        if part.get("type") != "tool":
            continue
        if not identifier(part.get("tool")) or not isinstance(part.get("state"), dict):
            raise ValueError("AMS 工具调用缺少 tool 或 state")
        key = identifier(part.get("id")) or f'{entry.info["id"]}/parts/{index}'
        call_id = identifier(part.get("call_id")) or key
        tools.append((index, key, call_id, part))
    return sorted(tools, key=lambda tool: clock(tool[3]["state"], "start") or 0)


def project(records, items, *, session, filename, format_id, agent):
    ordered = sorted(items.items(), key=lambda item: (item[1].created or 0, item[1].index is not None))
    times = [e.created for _, e in ordered if e.created]
    times.extend(start for _, e in ordered for p in e.parts
                 if p.get("type") == "tool" and (start := clock(mapping(p.get("state")), "start")))
    origin = min(times, default=None)
    messages, calls, locations = [], [], {}

    def offset(instant):
        return (instant - origin) * 1000 if instant and origin else None

    def add(key, kind, title, role, body, ref, start, end=None, **fields):
        if key in locations:
            raise ValueError("AMS 消息或工具 ID 重复，无法定位原文")
        locations[key] = [entry.record, ref]
        step = len(messages)
        messages.append(Message(step=step, role=role, content=body, source_step=key,
                                name=title if role == "tool" else "",
                                judgable=False if role in ("user", "system") else None))
        calls.append(CapturedCall(span_id=key, title=title, kind=kind, steps=[step],
                                  start_offset_us=offset(start), end_offset_us=offset(end), **fields))

    for mid, entry in ordered:
        info, start, content = entry.info, entry.created, entry.content
        role = info["role"]
        if role == "user" and identifier(info.get("system")):
            # Conversation history in system is context, not another human turn.
            system = info["system"]
            add(f"{mid}/system", "SYSTEM", "系统上下文", "system", system,
                entry.path + "/info/system", start, start, input=system)
        if role != "assistant":
            if not content.strip():
                raise ValueError("AMS 用户或系统消息缺少文本")
            add(mid, role.upper(), "用户输入" if role == "user" else "系统上下文",
                role, content, entry.path, start, start, input=content)
            continue

        tools = tool_parts(entry)
        output = {"role": "assistant", "content": content}
        if tools:
            output["tool_calls"] = [
                {"id": call_id, "type": "function", "function": {
                    "name": part["tool"], "arguments": part["state"].get("input")}}
                for _, _, call_id, part in tools
            ]
        finish = identifier(info.get("finish")) or next((
            identifier(p.get("reason")) for p in reversed(entry.parts) if p.get("type") == "step-finish"), "")
        body = chat_body(payload(output), content)
        if info.get("error"):
            output["error"] = info["error"]
            body += "\n[error] " + text(payload(info["error"]))
        parent = identifier(info.get("parent_id"))
        end = clock(info, "completed")
        failed = bool(info.get("error")) or failed_finish(finish)
        add(mid, "LLM", identifier(info.get("model_id")) or "模型回复", role,
            body or f"[finish: {finish or 'unknown'}]", entry.path, start, end,
            parent_id=parent if parent in locations else None, output=output, finish_reason=finish or None,
            status_code="error" if failed else "completed" if end or finish else None)

        # The timeline shows invocation order. A result becomes visible only on return.
        first_tool = len(calls)
        for index, key, call_id, part in sorted(tools, key=lambda tool: clock(tool[3]["state"], "end") or 0):
            state = part["state"]
            result, status, code = tool_result(state)
            report = {"tool_call_id": call_id, "status": status or "unknown"}
            if code is not None:
                report["exit_code"] = code
            if mapping(state.get("metadata")).get("truncated") is True:
                report["truncated"] = True
            if result is None:
                report["output_recorded"] = False
            response = text(report) + ("\n" + text(payload(result)) if result is not None else "")
            add(key, "TOOL", part["tool"], "tool", response, f"{entry.path}/parts/{index}",
                clock(state, "start"), clock(state, "end"), parent_id=mid, input=state.get("input"),
                output=result, status_code=status or None)
        calls[first_tool:] = sorted(calls[first_tool:], key=lambda c: c.start_offset_us or 0)

    user = next((m for m in messages if m.role == "user"), None)
    if not user:
        raise ValueError("AMS 缺少可定位的用户输入，请检查导出会话是否完整")
    identity = AgentIdentity(name=agent, key=json.dumps([format_id, agent], ensure_ascii=False),
                             span_id=user.source_step, field="adapter")
    source = AdapterSource(version=f"{format_id}-v1", payload={"records": records, "locations": locations},
                           calls=calls, time_origin_unix_us=origin * 1000 if origin else None)
    return Trajectory(title=f"{agent} · {session}", task_id=session, source=filename, agent_identity=identity,
                      task_description=user.content, messages=messages, adapter_source=source)


def resolve(source, span_id):
    number, path = source["locations"][span_id]
    value = source["records"][number - 1]
    for key in path.split("/")[1:]:
        value = value[int(key)] if isinstance(value, list) else value[key]
    return SourceRef(number, path), value


def normalize(data, hydrate):
    view = portable_view(data)
    source = data["adapter_source"]["payload"]
    spans, refs = [], {}
    for call in view["calls"]:
        key = call["span_id"]
        ref, raw = resolve(source, key)
        refs[key] = ref
        if hydrate:
            call["raw"] = raw if isinstance(raw, dict) else {"text": raw}
        attrs = {}
        if call["kind"] == "LLM":
            info = raw["info"]
            tokens = mapping(info.get("tokens"))
            attrs = {"gen_ai.response.model": info.get("model_id"), "gen_ai.provider.name": info.get("provider_id"),
                     "gen_ai.usage.input_tokens": tokens.get("input"), "gen_ai.usage.output_tokens": tokens.get("output")}
        elif call["kind"] == "TOOL":
            attrs = {"gen_ai.tool.name": call["title"], "gen_ai.tool.call.id": raw.get("call_id")}
        spans.append(captured_span(call, (ref,), view["time_origin_unix_us"],
                                   attributes={k: v for k, v in attrs.items() if v is not None}))
    edges = [StepSource(**row, source_ref=refs[row["span_id"]]) for row in view["message_sources"]]
    return execution(data, data["task_id"], view, spans, edges=edges)


def conversation(data, offset):
    rows = []
    for call in data["adapter_source"]["calls"]:
        step, key = call["steps"][0], call["span_id"]
        if call["kind"] == "USER":
            rows.append(turn(excerpt(call["input"], span_id=key, step=step)))
        elif rows and call["kind"] == "LLM":
            rows[-1]["output"] = output_excerpt(call["output"], "model", span_id=key, step=step,
                                                finish=call["finish_reason"], failed=call["status_code"] == "error")
    return turn_page(data, rows, offset)


def diagnosis_sources(trace):
    facts, steps = {}, {}
    for call in trace.adapter_source.calls:
        step = steps[call.span_id] = call.steps[0]
        event = {"LLM": "model_output", "TOOL": "tool_response", "USER": "human_feedback"}.get(call.kind)
        facts[step] = DiagnosisSource(
            span_id=call.span_id, span_kind=call.kind, parent_step=steps.get(call.parent_id),
            agent_name=trace.agent_identity.name if call.kind == "LLM" and trace.agent_identity else None,
            event_type="error" if call.status_code == "error" else event,
        )
    return facts


class AMSQuality(QualitySource):
    def delivery(self):
        # A reply to an earlier question cannot satisfy a later unanswered turn.
        last = next((call for call in reversed(self.calls) if call["kind"] in ("USER", "LLM")), None)
        if last and last["kind"] == "USER":
            return Delivery(reason="intermediate", source=last)
        return super().delivery()

    def read_tool(self, call):
        observed = super().read_tool(call)
        _, raw = resolve(self.trace.adapter_source.payload, call["span_id"])
        state = raw["state"]
        _, _, code = tool_result(state)
        return replace(observed, execution={"exit_code": code} if code is not None else None,
                       unavailable=mapping(state.get("metadata")).get("truncated") is True)


def quality(trace):
    return nullcontext(AMSQuality(trace, portable_view(trace.model_dump())))
