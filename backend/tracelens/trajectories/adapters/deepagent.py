"""Convert DeepAgent's span export into a chronological diagnosis input."""
import hashlib
import json
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush
from pathlib import Path

from tracelens.trajectories.diagnostic_content import chat_body, http_status, text, tool_contracts
from tracelens.trajectories.agent_identity import AgentOwnership, is_subagent
from tracelens.trajectories.models import DeepAgentProvenance, Message, Trajectory


FAILURE_REASONS = {"content_filter", "error", "failed", "ai_security_guard_input", "ai_security_guard_output"}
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


def decoded(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def obj(value):
    value = decoded(value)
    return value if isinstance(value, dict) else {}


def content_text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def chat_message(value):
    if not isinstance(value, dict) or value.get("role") not in ("system", "developer", "user", "assistant", "tool"):
        return None
    role = value["role"]
    content = chat_body(value, content_text(value.get("content")))
    return (role, content, content_text(value.get("name"))) if content else None


def failed_finish(value):
    return isinstance(value, str) and value.lower().replace("-", "_") in FAILURE_REASONS


def payload(value):
    """Keep captured execution payloads separate from HTTP credentials and headers."""
    if isinstance(value, dict):
        return {key: payload(item) for key, item in value.items()
                if key.lower() not in {"headers", "authorization", "cookie", "api_key", "apikey", "access_token", "password", "secret"}}
    if isinstance(value, list):
        return [payload(item) for item in value]
    return value


def present_value(value):
    return value is not None and value != "" and value != [] and value != {}


def span_kind(span, attributes):
    kind = str(span.get("ai_span_kind") or attributes.get("gen_ai.span.kind") or "SPAN").upper()
    if kind == "LLM":
        request = obj(span.get("span_input"))
        if request.get("tool_name") and "tool_params" in request and "messages" not in request:
            decision = obj(obj(span.get("span_output")).get("data"))
            if decision.get("action"):
                return "POLICY_CHECK"
    if kind in ("TOOL_GATEWAE", "TOOL_GATEWAY") and not (
        present_value(decoded(span.get("span_input"))) or present_value(decoded(span.get("span_output")))
    ):
        return "GATEWAY"
    return kind


def span_title(span, kind):
    name = span.get("span_name")
    display = span.get("span_display_name")
    labels = obj(display)
    if kind == "POLICY_CHECK":
        return f"工具策略检查 · {obj(span.get('span_input')).get('tool_name')}"
    if kind == "GATEWAY":
        return "工具网关"
    if kind == "API" and isinstance(name, str) and "/" in name:
        return "API 请求"
    for value in (labels.get("zh_CN"), labels.get("en_US"), display if not labels else None, name):
        if isinstance(value, str) and value.strip():
            return value
    return f"DeepAgent {kind}"


def span_error(attributes, output):
    error = obj(output.get("info")).get("error") or output.get("error")
    recorded = decoded(attributes.get("error"))
    if recorded in (None, "", False, "false"):
        return error or attributes.get("error.message")
    if recorded == output or recorded == error:
        return error or recorded
    return {"response": error, "recorded": recorded} if error else recorded


def error_signal(span, attributes, finish, error):
    return (str(span.get("status_code")).lower() in ("1", "2", "error", "failed", "timeout")
            or failed_finish(finish) or str(finish).lower() in ("aborted", "cancelled", "canceled", "timeout")
            or bool(error) or attributes.get("success") is False or (http_status(attributes) or 0) >= 400)


def file_metadata(request):
    files = request.get("file")
    if isinstance(files, dict):
        files = [files]
    if not isinstance(files, list):
        return []
    return [{key: item[key] for key in ("type", "name", "mime_type") if key in item}
            for item in files if isinstance(item, dict)]


def execution_payload(value):
    """Strip known capture envelopes, without removing matching keys from business data."""
    if not isinstance(value, dict):
        return value
    if "body" in value and ("header" in value or "headers" in value):
        body = payload(decoded(value["body"]))
        extra = {k: v for k, v in value.items() if k not in ("header", "headers", "body")}
        value = {**extra, "body": body} if extra else body
    if not isinstance(value, dict):
        return value
    result = {key: item for key, item in value.items() if key.lower() not in
              ("session_id", "sessionid", "token", "request_id", "header")}
    if "file" in result and isinstance(result["file"], (list, dict)):
        result["file"] = file_metadata(value)
    return result


def agent_request(request):
    if not isinstance(request, dict):
        return request
    result = {}
    seen = set()
    for key in ("message", "query", "task", "input", "context"):
        value = request.get(key)
        if present_value(value):
            identity = json.dumps(value, sort_keys=True, ensure_ascii=False)
            if identity not in seen:
                result[key] = value
                seen.add(identity)
    if files := file_metadata(request):
        result["files"] = files
    config = obj(request.get("deepagent_config"))
    for key in ("max_loop_iterations", "enable_compress"):
        if key in config:
            result[key] = config[key]
    if permission := obj(request.get("permission")).get("type"):
        result["permission_type"] = permission
    if set(result) == {"message"}:
        return result["message"]
    return result or None


def request_context(request):
    settings = {key: request[key] for key in ("model", "max_tokens", "max_completion_tokens", "tool_choice",
                "temperature", "top_p", "response_format", "parallel_tool_calls") if key in request}
    tools = request.get("tools")
    if isinstance(tools, list):
        settings["available_tools"] = [name for item in tools if (name := obj(obj(item).get("function")).get("name")
                                                                  or obj(item).get("name"))]
    return settings


def model_choice(output):
    choices = output.get("choices")
    return next((item for item in choices if isinstance(item, dict)), {}) if isinstance(choices, list) else {}


def agent_parts(output):
    parts = decoded(output.get("parts"))
    return [part for part in parts if isinstance(part, dict)] if isinstance(parts, list) else []


def agent_text(raw_output):
    output = obj(raw_output)
    if isinstance(raw_output, str):
        return raw_output
    chunks = [part["text"] for part in agent_parts(output)
              if part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str)]
    for key in ("content", "output", "result", "structured_output", "refusal"):
        value = output.get(key)
        if not present_value(value):
            continue
        rendered = content_text(payload(value))
        if rendered not in chunks and rendered != "\n".join(chunks):
            chunks.append(f"[{key}] {rendered}" if chunks or key in ("structured_output", "refusal") else rendered)
    return "\n".join(chunks)


def task_prompt(span):
    request = decoded(span.get("span_input"))
    if isinstance(request, str):
        return request.strip()
    return next((value for key in ("message", "query", "task", "input")
                 if isinstance(value := obj(request).get(key), str) and value.strip()), "")


def finish_reason(kind, attributes, output):
    finish = attributes.get("gen_ai.agent.step.finish_reason")
    if kind == "LLM":
        return model_choice(output).get("finish_reason") or finish
    if kind == "AGENT":
        return obj(output.get("info")).get("finish") or next(
            (part["reason"] for part in reversed(agent_parts(output)) if part.get("type") == "step-finish" and part.get("reason")),
            finish)
    return finish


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


def call_scope(span, spans_by_id, kinds):
    parent_id = span.get("parent_id")
    visited = {span["span_id"]}
    in_step = False
    while parent_id in spans_by_id and parent_id not in visited:
        kind = kinds[parent_id]
        if kind == "AGENT":
            return parent_id, in_step
        in_step = in_step or kind == "STEP"
        visited.add(parent_id)
        parent_id = spans_by_id[parent_id].get("parent_id")
    return None, in_step


def span_timeline(spans_by_id):
    """Order ready events by timestamp after honoring known span dependencies."""
    graph = TopologicalSorter()
    for span_id, span in spans_by_id.items():
        start = span_id, "start"
        end = span_id, "end"
        graph.add(end, start)
        parent_id = span.get("parent_id")
        if parent_id not in spans_by_id:
            continue
        graph.add(start, (parent_id, "start"))
        if span["end_time"] == spans_by_id[parent_id]["end_time"]:
            graph.add((parent_id, "end"), end)
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("DeepAgent span 的父子关系包含循环") from exc

    ready = []

    def enqueue(available_at=None):
        for span_id, phase in graph.get_ready():
            span = spans_by_id[span_id]
            time = span[f"{phase}_time"]
            if available_at is not None:
                time = max(time, available_at)
            # Unrelated completions are already observable at the next call's start.
            heappush(ready, (time, phase == "start", span["end_time"], span_id, phase))

    timeline = {}
    enqueue()
    while ready:
        time, _, _, span_id, phase = heappop(ready)
        event = span_id, phase
        timeline[event] = len(timeline)
        graph.done(event)
        enqueue(time)
    return timeline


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
    return Trajectory(title=Path(filename).stem, task_id=trace_id, dataset="deepagent", input_format="deepagent",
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
        trace.agent_identity = AgentOwnership({'deepagent': {'spans': list(group.values())}}).entry()
        traces.append(trace)
    return traces
