"""Ingest OTLP/JSON spans separately from projecting a linear Agent conversation.

Only a validated serial history may become failure-engine input. Other valid traces
keep the recorded spans and an inspection index, never a fabricated conversation.
"""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby

from ..agent_identity import AgentOwnership, otel_span
from ..conversation_view import turn_page
from ..diagnosis_sources import DiagnosisSource
from ..diagnostic_content import decoded, payload
from ..execution_model import execution_trace
from ..models import Message, OTelProvenance, RuntimeInput, Trajectory
from ..originals import json_file
from ..protocols import otlp
from ..protocols.otlp import INPUT, MODEL_OPS, OPERATION, OUTPUT, SYSTEM, TOOLS, Span
from ..registry import TrajectoryAdapter, UploadTemplate
from ..replay import ReplayCapture, ReplaySource, output_fields
from ..snapshots import refresh_projection
from ..span_conversation import otel_turns
from ..span_execution import otel_execution, otel_presentation
from ..span_quality import otel_quality

PROJECTION_VERSION = "otel-evidence-v3"
OBSERVED_VERSION = "otel-observed-v1"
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
    raw_inputs = otlp.require_array(otlp.structured_value(attrs.get(INPUT, []), INPUT), INPUT)
    raw_outputs = otlp.require_array(otlp.structured_value(attrs.get(OUTPUT, []), OUTPUT), OUTPUT)
    inputs = otlp.parse_messages(raw_inputs, INPUT)
    outputs = otlp.parse_messages(raw_outputs, OUTPUT)
    instructions = []
    if SYSTEM in attrs:
        instructions.append({"role": "system", "name": "", "content": otlp.parts_text(otlp.structured_value(attrs[SYSTEM], SYSTEM))})
    return _Capture(raw_inputs, inputs, raw_outputs, outputs, instructions, otlp.structured_value(attrs.get(TOOLS), TOOLS))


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
    finish = otlp.response_finish(outer.attrs)
    if finish and finish.lower() not in {"stop", "end_turn"} and finish != otlp.response_finish(inner.attrs):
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


def _assistant_output(call, output, raw, wrapper):
    if output["role"] != "assistant" and not (wrapper and output["role"] == "user"):
        raise _NotLinear(f"span {call.id} 输出角色为 {output['role']}，缺少可确认 assistant 回复的证据")
    if "role" not in raw and (call.attrs.get(OPERATION) not in MODEL_OPS or raw.get("tool_call_id")
                              or any(p["type"] == "tool_call_response" for p in raw.get("parts", []))):
        raise _NotLinear(f"span {call.id} 输出缺少角色，无法确认模型回复")
    return {**otlp.projected_reply(output), "name": output["name"] or str(call.attrs.get("gen_ai.agent.name") or "")}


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
        history.append(otlp.message_identity(item))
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
        incoming = [otlp.message_identity(m) for m in snapshot]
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
                for key, result in otlp.tool_results(raw_inputs[index]):
                    observations[key].append((i, call.start, otlp.json_text(result)))
        if duplicate_system:
            messages[0].source_refs.append(call.ref(SYSTEM))
        if wrapper:
            count = len(captures[wrapper.id].inputs)
            for index, message in enumerate(messages[-count:]):
                message.source_refs.append(wrapper.ref(INPUT, index))
        raw_outputs, outputs = capture.raw_outputs, capture.outputs
        if outputs and TOOLS in call.attrs:
            schema = otlp.json_text(capture.definitions)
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
            finish = raw.get("finish_reason") or raw.get("finished_reason") or otlp.response_finish(call.attrs)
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
        accepted = {otlp.json_text(raw)}
        if isinstance(raw, str):
            try:
                accepted.add(otlp.json_text(json.loads(raw)))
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
                      agent_identity=AgentOwnership(map(otel_span, provenance.spans)).entry())


def rebuild_import(source, filename):
    """Rebuild a prior projection from the saved spans, retaining their original locations."""
    spans = {}
    for entry in source.spans:
        raw = entry["span"]
        span = Span(raw, entry.get("resource", {}), entry.get("scope", {}), entry["location"],
                    otlp.read_attributes(raw.get("attributes", [])), otlp.timestamp_ns(raw["startTimeUnixNano"]),
                    otlp.timestamp_ns(raw["endTimeUnixNano"]))
        spans[span.id] = span
    return _convert_trace(spans, filename)


def convert_envelopes(envelopes, filename):
    """One trajectory per traceId, joining OTLP JSONL batches within this file."""
    traces = []
    for spans in otlp.read_spans(envelopes).values():
        if not any(any(k.startswith("gen_ai.") for k in s.attrs) for s in spans.values()):
            continue
        traces.append(_convert_trace(spans, filename))
    if not traces:
        raise ValueError("OTel 文件没有包含 gen_ai.* 属性的 GenAI trace")
    return traces


def partition_records(envelopes):
    """Split even within one scope. Non-GenAI traces can be skipped by the importer."""
    documents = defaultdict(list)
    for envelope in envelopes:
        resources = defaultdict(list)
        for resource in envelope["resourceSpans"]:
            scopes = defaultdict(list)
            for scope in resource.get("scopeSpans", []):
                spans = defaultdict(list)
                for span in scope.get("spans", []):
                    spans[span["traceId"].lower()].append(span)
                for key, items in spans.items():
                    scopes[key].append({**scope, "spans": items})
            for key, items in scopes.items():
                resources[key].append({**resource, "scopeSpans": items})
        for key, items in resources.items():
            documents[key].append({**envelope, "resourceSpans": items})
    if len(documents) == 1:
        # Empty scopes and other file-level metadata still belong to this single trace.
        return {next(iter(documents)): envelopes}
    return documents


def _stored_otlp(spans):
    """Restore envelope order from the locations saved before original files were retained."""
    positioned = []
    for index, item in enumerate(spans):
        indices = re.findall(r"\[(\d+)\]", item.get("location") or "")
        position = tuple(map(int, indices)) if len(indices) == 4 else (0, index, 0, 0)
        positioned.append((position, item))
    positioned.sort(key=lambda row: row[0])
    documents = []
    for _, document in groupby(positioned, key=lambda row: row[0][0]):
        resources = []
        for _, resource in groupby(document, key=lambda row: row[0][1]):
            rows = list(resource)
            scopes = []
            for _, scope in groupby(rows, key=lambda row: row[0][2]):
                entries = [item for _, item in scope]
                scopes.append({"scope": entries[0].get("scope", {}), "spans": [e.get("span", e) for e in entries]})
            resources.append({"resource": rows[0][1].get("resource", {}), "scopeSpans": scopes})
        documents.append({"resourceSpans": resources})
    return documents


def restore_original(data, jsonl):
    if spans := (data.get("otel") or {}).get("spans"):
        return json_file(_stored_otlp(spans), jsonl)
    return None


def refresh(trace):
    source = trace.otel
    if not source or not source.spans or source.adapter_version == PROJECTION_VERSION:
        return trace, None
    updated = rebuild_import(source, trace.source)
    if updated.linear_error:
        # Never substitute a display-only span index for an older message snapshot.
        raise ValueError(updated.linear_error)
    return refresh_projection(trace, updated, PROJECTION_VERSION,
                              otel=updated.otel, runtime_inputs=updated.runtime_inputs,
                              task_description=updated.task_description)


def otel_diagnosis_sources(trace: Trajectory) -> dict[int, DiagnosisSource]:
    refs = defaultdict(list)
    if trace.otel and trace.otel.spans:
        # Execution identifiers are normalized for joining spans. Preserve the
        # original ID spelling and trace association in the engine's contract.
        original = {(m.step, r.span_id.lower(), r.attribute, r.message_index): r
                    for m in trace.messages for r in m.source_refs}
        for edge in execution_trace(trace).step_sources:
            ref = original[edge.step, edge.span_id, edge.field, edge.message_index]
            refs[edge.step].append(ref.model_dump())
    else:
        # Older stored reports can retain message citations without the spans.
        for message in trace.messages:
            if message.source_refs:
                refs[message.step] = [ref.model_dump() for ref in message.source_refs]
    # Tool names and span titles are not agent identities.
    return {
        message.step: DiagnosisSource(
            agent_name=message.name if message.role == "assistant" else None,
            metadata={"source_refs": refs[message.step]} if message.step in refs else {},
        )
        for message in trace.messages
        if message.step in refs or (message.role == "assistant" and message.name)
    }


class OTelReplay(ReplaySource):
    allow_task_fallback = False

    def selectable(self, call):
        return call["has_request"]

    def capture(self, call, facts):
        attrs = next(span.attributes for span in facts.spans if span.span_id == call["span_id"])
        try:
            request = otlp.otel_request(attrs) or {"messages": []}
        except (ValueError, KeyError, TypeError, AttributeError):
            # Preserve the address of a capture whose parts cannot all be replayed.
            request = {"messages": []}
        details = {"finish_reason": call.get("finish_reason")}
        if isinstance(attrs.get("gen_ai.request.model"), str):
            details["original_model"] = attrs["gen_ai.request.model"]
        return ReplayCapture(request, self.output(call), mode="reconstructed", details=details)

    def output_message(self, value):
        if value == []:
            return {"content": None}
        # A multi-candidate capture has no selected answer. Keep the full list.
        if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
            try:
                return output_fields(otlp.otel_chat_message(value[0])[0])
            except (ValueError, KeyError, TypeError, AttributeError):
                return {}
        return super().output_message(value)

    def request_packet(self, span, fields):
        if INPUT not in span.attributes:
            return None
        return payload({k: decoded(v) for k, v in span.attributes.items() if k in otlp.OTEL_PACKET_ATTRIBUTES})


ADAPTER = TrajectoryAdapter(
    template=UploadTemplate("otel-genai-template.json", "OTel GenAI"),
    id="otel_genai", label="OTel GenAI", matches=is_otlp, convert_batch=convert_envelopes,
    partition_records=partition_records, restore_original=restore_original,
    prepare_failure=refresh, diagnosis_sources=otel_diagnosis_sources,
    replay=OTelReplay, normalize=otel_execution, present=otel_presentation,
    conversation=lambda data, offset: turn_page(data, otel_turns(data), offset),
    quality=otel_quality, quality_profile="otel-tool-evidence-v4",
)
