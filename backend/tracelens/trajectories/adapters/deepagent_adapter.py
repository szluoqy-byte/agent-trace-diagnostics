"""Convert DeepAgent's span export into a chronological diagnosis input."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from ..agent_identity import AgentOwnership, deepagent_span, is_subagent
from ..conversation_view import turn_page
from ..diagnosis_sources import DiagnosisSource
from ..diagnostic_content import (
    content_text,
    decoded,
    failed_finish,
    http_status,
    model_choice,
    obj,
    payload,
    text,
    tool_contracts,
)
from ..models import DeepAgentProvenance, Message, Trajectory
from ..originals import json_file
from ..protocols.deepagent import (
    agent_parts,
    agent_request,
    agent_text,
    call_scope,
    chat_message,
    error_signal,
    execution_payload,
    finish_reason,
    present_value,
    request_context,
    span_error,
    span_kind,
    span_title,
    task_prompt,
)
from ..registry import TrajectoryAdapter, UploadTemplate
from ..snapshots import refresh_projection
from ..sources import deepagent_sources
from ..span_conversation import deepagent_turns
from ..span_execution import deepagent_execution, deepagent_presentation
from ..span_layout import span_timeline
from ..span_quality import deepagent_quality

FORMAT = "deepagent"
OBSERVATION_ATTRIBUTES = (
    "gen_ai.agent.step.id", "gen_ai.agent.step.round", "gen_ai.agent.step.finish_reason",
    "gen_ai.model_name", "gen_ai.tool.name", "tool.name", "tool.type", "skill.name",
    "http.status_code", "success", "operation", "error.type", "error.message",
)
PROJECTION_VERSION = 'deepagent-evidence-v3'
FRAMEWORK = (
    f"{PROJECTION_VERSION}. POLICY_CHECK records decisions, not executions. GATEWAY records transport. "
    "Use the span kind to distinguish tool results from other observations carried by the tool role. "
    "Unchanged context refers only to the preceding captured request in the same conversation. "
    "Each DeepAgent step records one completed span. Its Input and Output sections describe the request and result. "
    "The parent_span_id links the span to its caller. Calls can overlap, and steps are ordered by completion. "
    "Span status describes execution, while the task outcome describes business success or failure. "
    "Assistant messages in the main conversation are model actions. A diagnostic candidate still needs evidence of an error."
)


def is_deepagent(data):
    if not isinstance(data, dict) or not isinstance(result := data.get("result"), dict):
        return False
    return "spans" in result and ("totalSpans" in result or "currentTime" in data)


def span_message(span, kind, attributes, request, response, *, role, auxiliary, finish, error):
    title = span_title(span, kind)
    details = {"span_id": span["span_id"], "parent_span_id": span.get("parent_id"), "kind": kind, "name": title}
    if kind == "AGENT" and is_subagent(span):
        details["scope"] = "subagent"
    if kind == "LLM":
        details["scope"] = "auxiliary or unscoped" if auxiliary else "main conversation"
    metadata = {key: attributes[key] for key in OBSERVATION_ATTRIBUTES if present_value(attributes.get(key))}
    if kind == "GATEWAY":
        metadata.pop("gen_ai.tool.name", None)
    if (code := http_status(attributes)) is not None:
        metadata["http.status_code"] = code
    if guard := span.get("guardrail_result") or attributes.get("gen_ai.guardrail.result"):
        metadata["guardrail_result"] = guard
    if finish:
        metadata.pop("gen_ai.agent.step.finish_reason", None)
    if error == metadata.get("error.message"):
        metadata.pop("error.message", None)
    status_code = span.get("status_code")
    judgable = (role == "assistant" or error_signal(span, attributes, finish, error)
                or (kind.startswith("TOOL") and present_value(request))
                or (kind not in {"LLM", "AGENT"} and present_value(response)))
    if details["parent_span_id"] is None:
        details.pop("parent_span_id")
    # Successful infrastructure spans still have a position and parent, but no diagnostic body.
    if (kind in {"SPAN", "RISK_CHECK", "GATEWAY", "LLM_GATEWAY"} and not judgable
            and not any(present_value(v) for v in (request, response, finish, error))):
        header = f"[{kind}] {title} · id={span['span_id']}"
        if span.get("parent_id"):
            header += f" · parent={span['parent_id']}"
        if present_value(status_code):
            header += f" · status={status_code}"
        if metadata:
            header += " " + text(metadata)
        return Message(step=0, role=role, content=header, name=title,
                       source_step=f"{span['span_id']}:span", judgable=False)
    sections = [("Span", details), ("Input", request), ("Output", response), ("Span status code", status_code),
                ("Finish reason", finish), ("Error", error), ("Attributes", metadata)]
    content = "\n\n".join(f"[{label}]\n{content_text(value)}" for label, value in sections if present_value(value))
    return Message(step=0, role=role, content=content, name="" if role == "assistant" else title,
                   source_step=f"{span['span_id']}:span", judgable=judgable)


def request_delta(previous, incoming):
    """Compare adjacent snapshots in order, including system instructions and prior output."""
    prefix = 0
    for old, new in zip(previous, incoming):
        if old != new:
            break
        prefix += 1
    lines = []
    if prefix < len(previous):
        lines.append(f"[Context changed] Retained prefix: {prefix} of {len(previous)} prior messages.")
    for role, content, name in incoming[prefix:]:
        label = f"{role} ({name})" if name else role
        lines.append(f"{label}: {content}")
    return "\n".join(lines) or ("Previously recorded conversation history." if incoming else "")


def convert_trace(trace_id, spans, filename, outcome):
    spans_by_id = {span["span_id"]: span for span in spans}
    timeline = span_timeline(spans_by_id)
    ordered = [spans_by_id[span_id] for span_id, phase in timeline if phase == "start"]
    attributes = {span["span_id"]: obj(span.get("attributes")) for span in ordered}
    kinds = {span["span_id"]: span_kind(span, attributes[span["span_id"]]) for span in ordered}
    llm_scopes = {span_id: call_scope(span, spans_by_id, kinds) for span_id, span in spans_by_id.items()
                  if kinds[span_id] == "LLM"}
    agents_with_steps = {owner for owner, in_step in llm_scopes.values() if in_step}
    agents = [span for span in ordered if kinds[span["span_id"]] == "AGENT"]
    main_agents = [span for span in agents if not is_subagent(span) and not call_scope(span, spans_by_id, kinds)[0]]
    task = next((message for span in (main_agents or agents) if (message := task_prompt(span))), "")
    terminal = max(main_agents, key=lambda span: timeline[span["span_id"], "end"], default=None)

    if not task:
        task = next((question for span in ordered if kinds[span["span_id"]] == "API"
                     and isinstance(question := obj(span.get("span_input")).get("AGENT_USER_QUESTION"), str)
                     and question.strip()), "")
    conversations = {}
    policy_seen = {}
    replies_by_agent = defaultdict(list)
    finishes_by_agent = {}
    completed = {}
    deferred_agents = {}
    terminal_finish = None
    terminal_has_answer = False
    for span in ordered:
        span_id = span["span_id"]
        kind = kinds[span_id]
        attrs = attributes[span_id]
        raw_input = decoded(span.get("span_input"))
        raw_output = decoded(span.get("span_output"))
        output = obj(raw_output)
        request, response = payload(raw_input), payload(raw_output)
        finish = finish_reason(kind, attrs, output)
        error = span_error(attrs, output)
        owner, in_step = llm_scopes.get(span_id, (None, False))
        auxiliary = kind == "LLM" and owner in agents_with_steps and not in_step
        role = "tool"
        if kind == "POLICY_CHECK":
            request = {key: request[key] for key in ("tool_name", "tool_params", "input") if present_value(request.get(key))}
            identity = (span.get("parent_id") or span_id, json.dumps(request, sort_keys=True, ensure_ascii=False))
            prior = policy_seen.get(identity)
            if prior and timeline[prior, "end"] < timeline[span_id, "start"]:
                request = {"tool_name": request["tool_name"], "same_parameters_as_span": prior}
            else:
                policy_seen[identity] = span_id
        elif kind == "LLM":
            packet = obj(request)
            request_messages = packet.get("messages")
            choice = model_choice(output)
            group = (owner or span_id, auxiliary)
            incoming = []
            if isinstance(request_messages, list):
                settings = request_context(packet)
                digest = hashlib.sha256(json.dumps(request_messages, sort_keys=True, ensure_ascii=False).encode()).digest()
                prior = conversations.get(group)
                if prior and timeline[prior["span"], "end"] >= timeline[span_id, "start"]:
                    prior = None  # Concurrent requests cannot depend on each other's replies.
                incoming = [msg for item in request_messages if (msg := chat_message(item))]
                if prior and prior["digest"] == digest:
                    request = f"Same messages as span {prior['source']}."
                else:
                    request = request_delta(prior["context"] if prior else [], incoming)
                if settings and (not prior or prior["settings"] != settings):
                    request += "\nRequest settings: " + content_text(settings)
                if contracts := tool_contracts(packet.get("tools"), choice.get("message")):
                    request += "\nRequested tool constraints: " + text(contracts)
                if not task and not auxiliary:
                    task = next((content for role_name, content, _ in incoming if role_name == "user"), "")
                conversations[group] = {
                    "span": span_id, "digest": digest, "settings": settings, "context": incoming,
                    "source": prior["source"] if prior and prior["digest"] == digest else span_id,
                }
            if choice and choice.get("message") is not None:
                response = payload(choice.get("message"))
            elif error and output.get("error") == error:
                response = {k: v for k, v in obj(response).items() if k not in ("error", "type")}
            if isinstance(response, dict) and choice and "role" not in response:
                response = {"role": "assistant", **response}
            reply = chat_message(response)
            end = timeline[span_id, "end"]
            if not auxiliary and reply and reply[0] == "assistant":
                role = "assistant"
                response = reply[1]
                incoming.append(reply)
                replies_by_agent[owner].append((end, reply[1]))
            latest = finishes_by_agent.get(owner)
            if not auxiliary and (latest is None or end >= latest[0]):
                finishes_by_agent[owner] = (end, finish)
        elif kind == "AGENT":
            request = agent_request(request)
            parts = agent_parts(output)
            answer = agent_text(raw_output)
            output_events = [payload(part) for part in parts if part.get("type") not in
                             ("text", "output_text", "step-start", "step-finish")]
            if span is terminal:
                terminal_finish = finish
                terminal_has_answer = bool(answer.strip())
            deferred_agents[span_id] = request, answer, output_events, finish, payload(error)
            continue
        if kind in ("API", "CONTROL", "FLOW") or (kind == "LLM" and "header" in obj(raw_input)):
            request, response = execution_payload(request), execution_payload(response)
        if kind == "LLM" and isinstance(error, dict):
            error = {key: value for key, value in error.items() if key != "request_id"}
        completed[span_id] = span_message(span, kind, attrs, request, response, role=role,
                                          auxiliary=auxiliary, finish=finish, error=payload(error))

    for span_id, (request, answer, events, finish, error) in deferred_agents.items():
        # Agent and model spans can both report the terminal answer.
        previous = max((item for item in replies_by_agent[span_id] if item[0] < timeline[span_id, "end"]),
                       key=lambda item: item[0], default=None)
        if previous and previous[1] == answer:
            answer = ""
        role = "assistant" if answer.strip() else "tool"
        response = "\n".join(filter(None, (answer, content_text(events) if events else "")))
        completed[span_id] = span_message(spans_by_id[span_id], "AGENT", attributes[span_id], request, response,
                                          role=role, auxiliary=False, finish=finish, error=error)

    messages = [completed[span_id] for span_id, phase in timeline if phase == "end"]
    for index, message in enumerate(messages):
        message.step = index

    fallback_finish = finishes_by_agent.get(None, (0, None))
    last_model_finish = finishes_by_agent.get(terminal["span_id"], fallback_finish) if terminal else fallback_finish
    observed_finish = terminal_finish or (last_model_finish[1] if not terminal_has_answer else None)
    if outcome == "unknown" and failed_finish(observed_finish):
        outcome = "failed"
    return Trajectory(title=Path(filename).stem, task_id=trace_id, dataset="deepagent", input_format=FORMAT,
                      task_description=task, outcome=outcome, messages=messages, source=filename,
                      agent_framework_description=FRAMEWORK)


def convert_deepagent(data, filename):
    result = data["result"]
    spans = result.get("spans")
    if not isinstance(spans, list) or not spans:
        raise ValueError("DeepAgent 导出需要非空的 result.spans 数组")
    groups = defaultdict(dict)
    originals = defaultdict(list)
    for span in spans:
        if (not isinstance(span, dict)
                or not all(isinstance(span.get(key), str) and span[key].strip() for key in ("trace_id", "span_id"))
                or not all(type(span.get(key)) is int for key in ("start_time", "end_time"))
                or span.get("parent_id") is not None and not isinstance(span["parent_id"], str)):
            raise ValueError("DeepAgent span 的 ID、父 ID 或时间字段无效")
        group = groups[span["trace_id"]]
        if span["span_id"] in group and group[span["span_id"]] != span:
            raise ValueError("DeepAgent 导出包含冲突的重复 span")
        group[span["span_id"]] = span
        originals[span["trace_id"]].append(span)
    outcome = result.get("outcome", data.get("outcome")) if len(groups) == 1 else None
    if outcome not in ("failed", "succeeded"):
        outcome = "unknown"
    metadata = {**data, "result": {key: value for key, value in result.items() if key != "spans"}}
    traces = []
    for trace_id, group in groups.items():
        trace = convert_trace(trace_id, list(group.values()), filename, outcome)
        trace.deepagent = DeepAgentProvenance(trace_id=trace_id, spans=originals[trace_id], export_metadata=metadata)
        trace.agent_identity = AgentOwnership(map(deepagent_span, group.values())).entry()
        traces.append(trace)
    return traces


def restore_original(data, jsonl):
    if source := data.get("deepagent"):
        meta = source.get("export_metadata") or {}
        return json_file([{**meta, "result": {**meta.get("result", {}), "spans": source["spans"]}}], jsonl)
    return None


def refresh(trace):
    source = trace.deepagent
    if not source or trace.agent_framework_description == FRAMEWORK:
        return trace, None
    updated = convert_trace(source.trace_id, source.spans, trace.source, trace.outcome)
    return refresh_projection(trace, updated, PROJECTION_VERSION)


def deepagent_diagnosis_sources(trace: Trajectory) -> dict[int, DiagnosisSource]:
    sources = {}
    for step, (span_id, kind, owner, parent) in deepagent_sources(trace).items():
        # A capture-only observation can have the same message role as a tool.
        if kind in {"AGENT", "STEP"}:
            event_type, actor = "agent_step", "agent"
        elif kind == "LLM":
            event_type, actor = "model_output", "agent"
        elif kind.startswith("TOOL") or kind == "EXECUTE_TOOL":
            event_type, actor = None, None
        else:
            event_type, actor = "observation", "observation"
        sources[step] = DiagnosisSource(
            span_id=span_id, span_kind=kind, agent_name=owner, parent_step=parent,
            event_type=event_type, actor_kind=actor, module=None if event_type == "agent_step" else kind.lower(),
        )
    return sources


ADAPTER = TrajectoryAdapter(
    template=UploadTemplate("deepagent-template.json", "DeepAgent JSON"),
    id=FORMAT, label="DeepAgent", matches=is_deepagent, convert=convert_deepagent,
    restore_original=restore_original, prepare_failure=refresh, diagnosis_sources=deepagent_diagnosis_sources,
    normalize=deepagent_execution, present=deepagent_presentation,
    conversation=lambda data, offset: turn_page(data, deepagent_turns(data), offset),
    quality=deepagent_quality, quality_profile="span-tool-evidence-v3",
)
