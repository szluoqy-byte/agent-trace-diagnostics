"""Ingest OTLP/JSON spans separately from projecting a linear Agent conversation.

Only a validated serial history may become failure-engine input. Other valid traces
keep the recorded spans and an inspection index, never a fabricated conversation.
"""
from collections import defaultdict
from dataclasses import dataclass
import json
import re

from tracelens.trajectories.diagnostic_content import chat_body
from tracelens.trajectories.agent_identity import AgentOwnership
from tracelens.trajectories.models import Message, OTelProvenance, OTelSource, RuntimeInput, Trajectory


INPUT = "gen_ai.input.messages"
OUTPUT = "gen_ai.output.messages"
SYSTEM = "gen_ai.system_instructions"
PROJECTION_VERSION = "otel-evidence-v3"
OBSERVED_VERSION = "otel-observed-v1"
OPERATION = "gen_ai.operation.name"
MODEL_OPS = {"chat", "text_completion", "generate_content"}
TOOLS = "gen_ai.tool.definitions"
FRAMEWORK = (
    f"{PROJECTION_VERSION}. Finish reasons qualify a response, not a subsequent user instruction. "
    "A serial agent trajectory reconstructed from captured OpenTelemetry GenAI messages. "
    "Assistant messages are model decisions and tool-call requests; tool messages are "
    "results visible in a subsequent model input. Repeated input history is represented "
    "once. Earlier turns preloaded before the initial request are context only. "
    "Span status is transport telemetry, not the task outcome."
)


def is_otlp(data):
    # An existing message log may carry telemetry as an extra attachment.
    # Its explicit message format retains priority for backwards compatibility.
    return (isinstance(data, dict) and "resourceSpans" in data
            and not any(key in data for key in ("messages", "traj", "events", "trajectory")))


def _array(value, where):
    if not isinstance(value, list):
        raise ValueError(f"OTel {where} 必须是数组")
    return value


def _object(value, where):
    if not isinstance(value, dict):
        raise ValueError(f"OTel {where} 必须是对象")
    return value


def _attributes(entries):
    result = {}
    for entry in _array(entries, "attributes"):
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
        return [_value(v) for v in _array(_object(item, key).get("values", []), key)]
    if key == "kvlistValue":
        return _attributes(_object(item, key).get("values", []))
    if key in {"stringValue", "bytesValue"} and isinstance(item, str):
        return item
    if key == "boolValue" and type(item) is bool:
        return item
    if key == "intValue" and not isinstance(item, bool) and re.fullmatch(r"-?\d+", str(item)):
        return int(item)
    if key == "doubleValue" and type(item) in {int, float}:
        return item
    raise ValueError(f"OTel AnyValue 类型或值不合法：{key}")


def _structured(value, field):
    # Older instrumentations encode the structured attribute as a JSON string.
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"OTel {field} 不是有效的 JSON 内容") from exc
    return value


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _parts(parts):
    text = []
    for part in _array(parts, "message.parts"):
        _object(part, "message part")
        kind = part.get("type")
        if kind == "text" and isinstance(part.get("content"), str):
            text.append(part["content"])
        elif kind == "tool_call" and isinstance(part.get("name"), str):
            text.append(_json({k: part.get(k) for k in ("type", "id", "name", "arguments")}))
        elif kind == "tool_call_response" and "response" in part:
            text.append(_json({k: part[k] for k in ("type", "id", "name", "response", "is_error") if k in part}))
        else:
            # A text-only detector must not invent descriptions of media/opaque state.
            raise ValueError(f"OTel 暂不支持消息部分 {kind!r}，请提供文本及工具调用消息")
    return "\n".join(text)


def _messages(items, field):
    result = []
    for raw in items:
        _object(raw, field + " message")
        role = raw.get("role", "assistant" if field == OUTPUT else None)
        if not isinstance(role, str) or role not in {"user", "system", "assistant", "tool"}:
            raise ValueError(f"OTel 消息 role 不合法：{role!r}")
        if "parts" in raw:
            content = _parts(raw["parts"])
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


def _tool_results(message):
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


def _identity(message):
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


def _timestamp(value, where="span startTimeUnixNano/endTimeUnixNano"):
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
    for event in _array(raw.get("events", []), "events"):
        _object(event, "event")
        if not isinstance(event.get("name"), str) or not event["name"].strip():
            raise ValueError("OTel event.name 必须是非空字符串")
        if "timeUnixNano" in event:
            _timestamp(event["timeUnixNano"], "event.timeUnixNano")
        _attributes(event.get("attributes", []))
    for link in _array(raw.get("links", []), "links"):
        _validate_ids(_object(link, "link"), "link")
        _attributes(link.get("attributes", []))


def _read_spans(envelopes):
    groups = defaultdict(dict)
    for doc, envelope in enumerate(envelopes):
        for ri, resource in enumerate(_array(envelope["resourceSpans"], "resourceSpans")):
            _object(resource, "resourceSpans item")
            resource_info = _object(resource.get("resource", {}), "resource")
            _attributes(resource_info.get("attributes", []))
            for si, scope in enumerate(_array(resource.get("scopeSpans", []), "scopeSpans")):
                _object(scope, "scopeSpans item")
                scope_info = _object(scope.get("scope", {}), "scope")
                _attributes(scope_info.get("attributes", []))
                for pi, raw in enumerate(_array(scope.get("spans", []), "spans")):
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
                    start, end = _timestamp(raw.get("startTimeUnixNano")), _timestamp(raw.get("endTimeUnixNano"))
                    if end < start:
                        raise ValueError("OTel span 结束时间早于开始时间")
                    parent = raw.get("parentSpanId", "")
                    if not isinstance(parent, str) or (parent and not re.fullmatch(r"[a-fA-F0-9]{16}", parent)):
                        raise ValueError("OTel parentSpanId 必须是 16 位十六进制字符串")
                    span = Span(raw, resource_info, scope_info,
                                f"document[{doc}].resourceSpans[{ri}].scopeSpans[{si}].spans[{pi}]",
                                _attributes(raw.get("attributes", [])), start, end)
                    previous = groups[span.trace_id].get(span.id)
                    if previous and (previous.raw != raw or previous.resource != resource_info or previous.scope != scope_info):
                        raise ValueError(f"OTel spanId {span.id} 存在冲突的重复记录")
                    groups[span.trace_id][span.id] = previous or span
                    if len(groups) > 50 or len(groups[span.trace_id]) > 20000:
                        raise ValueError("OTel 单次最多 50 条 trace，每条最多 20000 个 span")
    return groups


class _NotLinear(Exception):
    """Valid capture that cannot be projected without inventing history or a branch."""


@dataclass
class _Capture:
    raw_inputs: list
    inputs: list
    raw_outputs: list
    outputs: list
    instructions: list
    definitions: object


def _capture(span):
    # Validate *all* recorded payloads before deciding on linearity. A concurrent
    # branch or an ignored wrapper must not hide a malformed OTLP message.
    attrs = span.attrs
    if OPERATION in attrs and (not isinstance(attrs[OPERATION], str) or not attrs[OPERATION].strip()):
        raise ValueError(f"OTel {OPERATION} 必须是非空字符串")
    raw_inputs = _array(_structured(attrs.get(INPUT, []), INPUT), INPUT)
    raw_outputs = _array(_structured(attrs.get(OUTPUT, []), OUTPUT), OUTPUT)
    inputs = _messages(raw_inputs, INPUT)
    outputs = _messages(raw_outputs, OUTPUT)
    instructions = []
    if SYSTEM in attrs:
        instructions.append({"role": "system", "name": "", "content": _parts(_structured(attrs[SYSTEM], SYSTEM))})
    return _Capture(raw_inputs, inputs, raw_outputs, outputs, instructions, _structured(attrs.get(TOOLS), TOOLS))


def _entry_agents(spans):
    # Resolve each parent chain once, including spans outside the message stream.
    entries = {}
    for key in spans:
        path = {}
        while key in spans and key not in entries:
            if key in path:
                raise ValueError("OTel span 父子关系存在循环")
            path[key] = spans[key]
            key = spans[key].parent_id
        owner = entries.get(key)
        for span in reversed(path.values()):
            if owner is None and span.attrs.get(OPERATION) == "invoke_agent":
                owner = span.id
            entries[span.id] = owner
    return entries


def _leaves(spans, candidates):
    ancestors = set()
    for span in candidates:
        parent = span.parent_id
        while parent in spans and parent not in ancestors:
            ancestors.add(parent)
            parent = spans[parent].parent_id
    return sorted((s for s in candidates if s.id not in ancestors), key=lambda s: (s.start, s.id))


def _confirmed_wrapper(outer, inner, captures):
    """Require independent content and timing evidence. Never infer a parent edge."""
    if (outer.attrs.get(OPERATION) not in {None, "invoke_agent", "invoke_workflow"}
            or inner.attrs.get(OPERATION) not in MODEL_OPS
            or not (outer.start < inner.start <= inner.end < outer.end)
            or outer.scope != inner.scope or outer.resource != inner.resource
            or outer.raw.get("links") or inner.raw.get("links")
            or str(outer.raw.get("status", {}).get("code")).lower() in {"2", "error", "failed", "status_code_error"}):
        return False
    finish = response_finish(outer.attrs)
    if finish and finish.lower() not in {"stop", "end_turn"} and finish != response_finish(inner.attrs):
        return False
    for key in ("gen_ai.agent.id", "gen_ai.agent.name", "gen_ai.conversation.id", "gen_ai.request.model",
                "gen_ai.response.id", "gen_ai.response.model", "gen_ai.provider.name", SYSTEM, TOOLS):
        if key in outer.attrs and outer.attrs[key] != inner.attrs.get(key):
            return False
    short, full = captures[outer.id], captures[inner.id]
    if (not 0 < len(short.inputs) < len(full.inputs) or short.inputs[-1]["role"] != "user"
            or not short.inputs[-1]["content"].strip()
            or short.raw_inputs != full.raw_inputs[-len(short.inputs):]
            or len(short.outputs) != 1 or len(full.outputs) != 1):
        return False
    reply = full.outputs[0]["content"].strip()
    # Repeated questions can legitimately get the same answer as an earlier turn.
    if not reply or any(item["role"] != "assistant" and reply == item["content"].strip() for item in full.inputs):
        return False
    # A role mismatch can be resolved only for a plain reply, never an action,
    # tool result, refusal or echoed user prompt.
    for capture in (short, full):
        raw = capture.raw_outputs[0]
        if (capture.outputs[0]["role"] not in {"assistant", "user"}
                or raw.keys() - {"role", "name", "content", "parts", "finish_reason", "finished_reason"}
                or any(part["type"] != "text" for part in raw.get("parts", []))):
            return False
    return {**short.raw_outputs[0], "role": "assistant"} == {**full.raw_outputs[0], "role": "assistant"}


def _serial_calls(spans, captures):
    candidates = [s for s in spans.values() if INPUT in s.attrs or OUTPUT in s.attrs
                  or s.attrs.get(OPERATION) in MODEL_OPS]
    leaves = _leaves(spans, candidates)
    if not leaves or not any(INPUT in call.attrs or OUTPUT in call.attrs for call in leaves):
        raise _NotLinear("未采集消息内容")
    if any(len(item.outputs) > 1 for item in captures.values()):
        raise _NotLinear("存在多个输出候选，无法确认实际采用的分支")
    calls, wrappers = [], {}
    i = 0
    while i < len(leaves):
        call = leaves[i]
        i += 1
        if i < len(leaves) and (leaves[i].start < call.end or leaves[i].start == call.start):
            inner = leaves[i]
            # Only an isolated pair without recorded parents can be an implicit
            # duplicate. Check the full outer interval, including its tail.
            if (call.parent_id or inner.parent_id or OPERATION in call.attrs
                    or (i + 1 < len(leaves) and leaves[i + 1].start < call.end)
                    or not _confirmed_wrapper(call, inner, captures)):
                raise _NotLinear("存在并发 GenAI 分支，无法确认单一消息顺序")
            wrappers[inner.id] = call
            call = inner
            i += 1
        calls.append(call)
    # The same exporter may include real parent edges, possibly through
    # intermediate instrumentation spans. A sole leaf has no competing branch.
    if len(leaves) == 1:
        inner = leaves[0]
        parent = spans.get(inner.parent_id)
        while parent:
            if OUTPUT in parent.attrs and _confirmed_wrapper(parent, inner, captures):
                wrappers[inner.id] = parent
                break
            parent = spans.get(parent.parent_id)
    return calls, wrappers, len(leaves) < len(candidates)


def wrapper_ids(edges):
    """Only a corroborating wrapper has a secondary OUTPUT, never a history snapshot."""
    return {edge.span_id for edge in edges if edge.field == OUTPUT and not edge.primary}


def projected_reply(raw):
    """Read a verified assistant OUTPUT edge without rewriting the captured packet."""
    if isinstance(raw, dict) and raw.get("role") in (None, "user"):
        return {**raw, "role": "assistant"}
    return raw


def _assistant_output(call, output, raw, wrapper):
    if output["role"] != "assistant" and not (wrapper and output["role"] == "user"):
        raise _NotLinear(f"span {call.id} 输出角色为 {output['role']}，缺少可确认 assistant 回复的证据")
    if "role" not in raw and (call.attrs.get(OPERATION) not in MODEL_OPS or raw.get("tool_call_id")
                              or any(p["type"] == "tool_call_response" for p in raw.get("parts", []))):
        raise _NotLinear(f"span {call.id} 输出缺少角色，无法确认模型回复")
    return {**projected_reply(output), "name": output["name"] or str(call.attrs.get("gen_ai.agent.name") or "")}


def _serial_projection(spans, captures):
    calls, wrappers, has_ancestors = _serial_calls(spans, captures)
    messages = []
    warnings = []
    task = None
    runtime_inputs = []
    finish_notes = {}
    last_schema = None
    history = []
    observations = defaultdict(list)

    def append(item, span, field, index):
        if len(messages) >= 20000:
            raise ValueError("OTel 转换后消息数超过每条轨迹 20000 条上限")
        history.append(_identity(item))
        ref = span.ref(field, index)
        messages.append(Message(step=len(messages), **item,
                                source_step=f"{span.trace_id}/{span.id}/{field}/{index}", source_refs=[ref],
                                judgable=item["role"] == "assistant",
                                compress_role="compress" if item["role"] == "tool" else "default"))

    for call in calls:
        capture = captures[call.id]
        if INPUT not in call.attrs:
            raise _NotLinear(f"span {call.id} 缺少输入消息，无法验证历史可见性")
        if not any(item["content"].strip() for item in capture.inputs):
            raise _NotLinear(f"span {call.id} 输入消息为空，无法还原任务上下文")
        raw_inputs, inputs, instructions = capture.raw_inputs, capture.inputs, capture.instructions
        wrapper = wrappers.get(call.id)
        if wrapper:
            warnings.append(f"外层 span {wrapper.id} 与模型 span {call.id} 的请求末尾及回复一致，已按一次模型调用还原。")
        duplicate_system = bool(instructions and inputs[0]["role"] == "system" and inputs[0]["content"] == instructions[0]["content"])
        snapshot = ([] if duplicate_system else instructions) + inputs
        refs = ([] if duplicate_system else [(SYSTEM, None)] * len(instructions)) + [(INPUT, i) for i in range(len(inputs))]
        incoming = [_identity(m) for m in snapshot]
        current = None
        if task is None:
            current = next((i for i in reversed(range(len(snapshot))) if snapshot[i]["role"] == "user"), None)
            if current is not None:
                task = snapshot[current]["content"]
        # Accept full growing snapshots. A truncated/changed history would falsely
        # expose discarded context to the detector, so stop linear projection.
        if history and incoming[:len(history)] != history:
            raise _NotLinear(f"span {call.id} 的输入历史与前序消息不一致（可能截断、改写或跨会话）")
        # Each leaf has a unique span ID. Index each tool observation only on first visibility.
        for i in range(len(history)):
            messages[i].source_refs.append(call.ref(*refs[i]))
        for i in range(len(history), len(snapshot)):
            append(snapshot[i], call, *refs[i])
            if current is not None and i < current:
                messages[i].judgable = False
            field, index = refs[i]
            if field == INPUT and snapshot[i]["role"] == "tool":
                for key, result in _tool_results(raw_inputs[index]):
                    observations[key].append((i, call.start, _json(result)))
        if duplicate_system:
            messages[0].source_refs.append(call.ref(SYSTEM))
        if wrapper:
            count = len(captures[wrapper.id].inputs)
            for index, message in enumerate(messages[-count:]):
                message.source_refs.append(wrapper.ref(INPUT, index))
        raw_outputs, outputs = capture.raw_outputs, capture.outputs
        if outputs and TOOLS in call.attrs:
            schema = _json(capture.definitions)
            context = (call.attrs.get("gen_ai.agent.id"), call.attrs.get("gen_ai.agent.name"), schema)
            if last_schema and last_schema[0] == context:
                schema = f"Same tool definitions as step #{last_schema[1]}."
            else:
                last_schema = context, len(messages)
            runtime_inputs.append(RuntimeInput(
                source_id=f"otel-tools-{call.id}", kind="tool_schema", content=schema,
                provenance=f"OTel {call.trace_id}/{call.id} gen_ai.tool.definitions",
                available_from=len(messages), visibility="agent_visible"))
        else:
            last_schema = None
        for i, output in enumerate(outputs):
            raw = raw_outputs[i]
            if wrapper:
                corrected = [s.id for s in (call, wrapper) if captures[s.id].outputs[0]["role"] == "user"]
                if corrected:
                    warnings.append(f"span {'、'.join(corrected)} 的输出标为 user，经交叉核对按 assistant 解析，原始报文保留。")
            output = _assistant_output(call, output, raw, wrapper)
            finish = raw.get("finish_reason") or raw.get("finished_reason") or response_finish(call.attrs)
            if isinstance(finish, str) and finish.strip() and finish.lower() not in {"stop", "end_turn", "tool_calls"}:
                finish_notes[len(messages)] = finish
            append(output, call, OUTPUT, i)
            if wrapper:
                messages[-1].source_refs.append(wrapper.ref(OUTPUT, i))
        if not outputs:
            warnings.append(f"span {call.id} 未采集输出，仅保留已记录的输入；未合成错误回答。")

    # Compare actual histories before adding capture-only annotations to the rendered turn.
    for step, reason in finish_notes.items():
        messages[step].content += f"\n[Finish reason] {reason}"

    # Tool execution is evidence, not proof that the agent observed its result.
    # Only results already present in a model input may gain a tool-span reference.
    tool_sources = defaultdict(list)
    for span in spans.values():
        if span.attrs.get(OPERATION) != "execute_tool":
            continue
        call_id = span.attrs.get("gen_ai.tool.call.id")
        raw = span.attrs.get("gen_ai.tool.call.result")
        if not isinstance(call_id, str) or not call_id or raw is None:
            continue
        accepted = {_json(raw)}
        if isinstance(raw, str):
            try:
                accepted.add(_json(json.loads(raw)))
            except json.JSONDecodeError:
                pass
        matched = False
        for step, observed_at, result in observations.get(call_id, ()):
            if span.end <= observed_at and result in accepted:
                ref = span.ref("gen_ai.tool.call.result")
                if ref not in tool_sources[step]:
                    tool_sources[step].append(ref)
                matched = True
        if not matched:
            warnings.append(f"工具 span {span.id} 的结果未在已采集输入中确认可见，仅保留原始 span。")
    for step, refs in tool_sources.items():
        if len(refs) == 1:
            messages[step].source_refs.extend(refs)
        else:
            warnings.append(f"消息 #{step} 匹配多个工具 span，未选择推测来源；以模型输入快照为准。")
    if has_ancestors:
        warnings.append("外层 Agent span 与内层调用重复记录消息，已采用最内层调用；外层 span 保留供查阅。")
    return messages, runtime_inputs, warnings, task or ""


def _inspection_index(spans, captures):
    # These are span locators, not model turns. No assistant/user roles, no
    # schema injection, and no arbitrary choice of output or tool observation.
    messages = []
    for span in _leaves(spans, [spans[key] for key in captures]):
        field = next((key for key in (OPERATION, INPUT, OUTPUT) if key in span.attrs), None)
        field = field or next(key for key in span.attrs if key.startswith("gen_ai."))
        capture = captures[span.id]
        operation = span.attrs.get(OPERATION) or span.raw.get("name") or span.id
        if operation == "execute_tool":
            args = "已采集" if span.attrs.get("gen_ai.tool.call.arguments") is not None else "未采集"
            result = "已采集" if span.attrs.get("gen_ai.tool.call.result") is not None else "未采集"
            detail = f"入参{args}，返回值{result}"
        else:
            detail = f"输入消息 {len(capture.inputs)} 条，输出消息 {len(capture.outputs)} 条"
        messages.append(Message(step=len(messages), role="system", judgable=False,
                                content=f"OTel 调用索引 · {operation}（{detail}）",
                                source_step=f"{span.trace_id}/{span.id}", source_refs=[span.ref(field)]))
    return messages


def _observed_task(spans, captures, entries):
    # A single entry Agent's request wins over any branch-local subtask.
    # Without one, never promote a branch selection or an earlier user turn.
    keys = {entries[key] or key for key in captures
            if entries[key] or INPUT in spans[key].attrs or OUTPUT in spans[key].attrs}
    requests = set()
    for key in keys:
        last_user = next((item["content"] for item in reversed(captures[key].inputs) if item["role"] == "user"), "")
        if not last_user.strip():
            return ""
        requests.add(last_user)
    return next(iter(requests)) if len(requests) == 1 else ""


def _capture_warnings(spans, captures):
    if len(spans) > 1 and not any(span.parent_id for span in spans.values()):
        yield "未采集 parentSpanId，调用按原始时间展示，未推断父子关系。"
    missing_operation = sum(1 for s in spans.values() if OPERATION not in s.attrs and
                            (INPUT in s.attrs or OUTPUT in s.attrs))
    missing_provider = sum(1 for s in spans.values() if s.attrs.get(OPERATION) in MODEL_OPS
                           and not s.attrs.get("gen_ai.provider.name"))
    if missing_operation:
        yield f"{missing_operation} 个消息 span 缺少 gen_ai.operation.name。"
    if missing_provider:
        yield f"{missing_provider} 个模型 span 缺少 gen_ai.provider.name。"
    if any("role" not in raw for item in captures.values() for raw in item.raw_outputs):
        yield "部分输出缺少 role，仅对可确认的模型回复按 assistant 解析。"


def _convert_trace(spans, filename):
    entries = _entry_agents(spans)
    captures = {s.id: _capture(s) for s in spans.values() if any(k.startswith("gen_ai.") for k in s.attrs)}
    trace_id = next(iter(spans.values())).trace_id
    try:
        messages, runtime_inputs, warnings, task = _serial_projection(spans, captures)
    except _NotLinear as exc:
        error = f"OTel GenAI {exc}。保留原始调用，无法建立失败归因所需的串行历史。"
        messages = _inspection_index(spans, captures)
        task = _observed_task(spans, captures, entries)
        runtime_inputs, warnings = [], [error]
        framework, version = "", OBSERVED_VERSION
    else:
        error, framework, version = "", FRAMEWORK, PROJECTION_VERSION
    warnings.extend(_capture_warnings(spans, captures))
    provenance = OTelProvenance(trace_id=trace_id, adapter_version=version, warnings=warnings, spans=[
        {"span": s.raw, "resource": s.resource, "scope": s.scope, "location": s.location}
        for s in sorted(spans.values(), key=lambda s: (s.start, s.id))])
    return Trajectory(title=f"{filename.rsplit('.', 1)[0]} · {trace_id[:8]}", task_id=trace_id,
                      dataset="otel_genai", task_description=task, messages=messages, source=filename,
                      agent_framework_description=framework, runtime_inputs=runtime_inputs, otel=provenance,
                      linear_error=error,
                      agent_identity=AgentOwnership({'otel': {'spans': provenance.spans}}).entry())


def rebuild_import(source, filename):
    """Rebuild a prior projection from the saved spans, retaining their original locations."""
    spans = {}
    for entry in source.spans:
        raw = entry["span"]
        span = Span(raw, entry.get("resource", {}), entry.get("scope", {}), entry["location"],
                    _attributes(raw.get("attributes", [])), _timestamp(raw["startTimeUnixNano"]),
                    _timestamp(raw["endTimeUnixNano"]))
        spans[span.id] = span
    return _convert_trace(spans, filename)


def convert_envelopes(envelopes, filename):
    """One trajectory per traceId, joining OTLP JSONL batches within this file."""
    traces = []
    for spans in _read_spans(envelopes).values():
        if not any(any(k.startswith("gen_ai.") for k in s.attrs) for s in spans.values()):
            continue
        traces.append(_convert_trace(spans, filename))
    if not traces:
        raise ValueError("OTel 文件没有包含 gen_ai.* 属性的 GenAI trace")
    return traces
