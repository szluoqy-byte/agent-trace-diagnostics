"""Project persisted span sources into the workbench call viewer."""

from tracelens.trajectories.agent_identity import is_subagent
from .models import trajectory_format
from .registry import registered_adapters
from tracelens.trajectories.sources import source_bundle, span_display_layout
from tracelens.trajectories.adapters.deepagent import (
    agent_text, error_signal, file_metadata, span_error,
)
from .diagnostic_content import decoded, http_status, model_choice, obj, payload
from tracelens.trajectories.deepagent_observations import observation_summary, observed_tools
from tracelens.trajectories.adapters.otel_genai import INPUT, OUTPUT, SYSTEM, _attributes, response_finish
from tracelens.trajectories.gdeclaw_view import build_gdeclaw_view, mapped_record_number


def _deepagent_execution(data):
    bundle = source_bundle(data)
    spans = {span["span_id"]: span for span in bundle["spans"]}
    calls = []
    for node in bundle["nodes"]:
        span = spans[node["span_id"]]
        attrs = obj(span.get("attributes"))
        output = obj(span.get("span_output"))
        error = span_error(attrs, output)
        calls.append({
            **node,
            "subagent": node["kind"] == "AGENT" and is_subagent(span),
            "deepagent_error": error_signal(span, attrs, node["finish_reason"], error),
            "parent_id": span.get("parent_id"),
            "input": span.get("span_input"),
            "output": span.get("span_output"),
            "raw": span,
        })
    origin_us = min((span["start_time"] for span in spans.values()), default=0)
    return {
        "calls": calls,
        "message_sources": [{**source, "primary": True} for source in bundle["message_sources"]],
        # Some DeepAgent exports use a relative clock. Only expose an epoch-scale origin.
        "time_origin_unix_us": origin_us if 10**15 <= origin_us < 10**17 else None,
    }


def _otel_execution(data):
    spans = []
    for record in data["otel"]["spans"]:
        raw = record["span"]
        spans.append({
            "span_id": raw["spanId"].lower(),
            "parent_id": (raw.get("parentSpanId") or "").lower() or None,
            "start_time": int(raw["startTimeUnixNano"]),
            "end_time": int(raw["endTimeUnixNano"]),
            "raw": raw,
        })
    calls = []
    for span, start, end, depth in span_display_layout(spans):
        raw = span["raw"]
        attrs = _attributes(raw.get("attributes", []))
        tool = attrs.get("gen_ai.operation.name") == "execute_tool"
        status = raw.get("status")
        calls.append({
            "span_id": span["span_id"],
            "parent_id": span["parent_id"],
            "title": raw.get("name") or span["span_id"],
            "kind": attrs.get("gen_ai.operation.name") or raw.get("kind") or "span",
            # Subtract as integers before converting, preserving sub-microsecond intervals.
            "start_offset_us": start / 1000,
            "end_offset_us": end / 1000,
            "duration_us": (end - start) / 1000,
            "depth": depth,
            "status_code": status.get("code") if isinstance(status, dict) else None,
            "finish_reason": response_finish(attrs),
            "input": attrs.get("gen_ai.tool.call.arguments") if tool else attrs.get(INPUT, attrs.get(SYSTEM)),
            "output": attrs.get("gen_ai.tool.call.result") if tool else attrs.get(OUTPUT),
            "raw": raw,
        })
    mappings = []
    for message in data["messages"]:
        refs = message.get("source_refs") or []
        primary = next((ref for ref in refs if ref["attribute"] == "gen_ai.tool.call.result"), None)
        if primary is None and refs:
            primary = refs[0]
        mappings.extend({
            "step": message["step"],
            "span_id": ref["span_id"].lower(),
            "field": ref["attribute"],
            "primary": ref is primary,
        } for ref in refs)
    origin_ns = min((span["start_time"] for span in spans), default=0)
    return {"calls": calls, "message_sources": mappings,
            "time_origin_unix_us": origin_ns // 1000 if spans else None}


def execution_view(data):
    adapter = registered_adapters().get(trajectory_format(data))
    if adapter and adapter.execution:
        return adapter.execution(data)
    source = data.get("adapter_source") or {}
    calls, mappings, depths = [], [], {}
    for item in source.get("calls", []):
        call = item.copy()
        steps = call.pop("steps")
        span = call["span_id"]
        start, end = call["start_offset_us"], call["end_offset_us"]
        depth = depths[span] = depths.get(call["parent_id"], -1) + 1
        calls.append({**call, "raw": {}, "depth": depth, "start_order": min(steps), "end_order": max(steps),
                      "duration_us": end - start if end is not None and start is not None else None})
        mappings.extend({"step": step, "span_id": span, "field": "content", "primary": True} for step in steps)
    view = {"calls": calls, "message_sources": mappings}
    if source:
        view["time_origin_unix_us"] = source.get("time_origin_unix_us")
    return view


def _deepagent_facts(call):
    raw = call["raw"]
    attrs = obj(raw.get("attributes"))
    output = obj(call["output"])
    request = obj(call["input"])
    kind = call["kind"]
    facts = {"status_error": str(call["status_code"]) in ("1", "2")}
    if attributes_error := attrs.get("error.type"):
        facts["error_type"] = str(attributes_error)[:100]
    code = http_status(attrs)
    if code is not None:
        facts["http_status"] = code
    error = span_error(attrs, output)
    if error:
        error = payload(error)
        detail = obj(error)
        text = detail.get("message") or detail.get("type") or error
        facts["error"] = str(text)[:600]
    if kind == "LLM":
        if model := request.get("model") or attrs.get("gen_ai.model_name"):
            facts["model"] = str(model)[:120]
        messages = request.get("messages")
        if isinstance(messages, list):
            facts["message_count"] = len(messages)
        message = obj(model_choice(output).get("message"))
        if isinstance(message.get("content"), str) and message["content"].strip():
            facts["reply"] = message["content"][:2400]
            facts["truncated"] = len(message["content"]) > 2400
        tools = message.get("tool_calls")
        if isinstance(tools, list):
            facts["requested_tools"] = [str(name)[:100] for item in tools
                                        if (name := obj(obj(item).get("function")).get("name"))]
    elif kind == "AGENT":
        text = agent_text(decoded(call["output"]))
        if text.strip():
            facts["reply"] = text[:2400]
            facts["truncated"] = len(text) > 2400
    if kind in ("AGENT", "API") and (files := file_metadata(request)):
        facts["files"] = [str(item["name"])[:180] for item in files if item.get("name")]
    elif kind == "POLICY_CHECK":
        facts["decision"] = str(obj(output.get("data")).get("action"))[:80]
    if kind == "STEP" and attrs.get("gen_ai.agent.step.round") is not None:
        facts["round"] = str(attrs["gen_ai.agent.step.round"])
    if kind == "RISK_CHECK" and (guard := raw.get("guardrail_result") or attrs.get("gen_ai.guardrail.result")):
        facts["decision"] = str(guard)[:80]
    return facts


def _recorded_issue(call, data):
    """Only flag explicit execution signals, independent of the task's business outcome."""
    status = str(call["status_code"]).lower()
    finish = str(call["finish_reason"]).lower().replace("-", "_")
    # GDEClaw already classifies failures from its indexed event metadata.
    output = {} if data.get("gdeclaw") else obj(call.get("output"))
    if (status in ("timeout", "timed_out") or finish == "timeout" or output.get("timed_out") is True
            or str(output.get("error")).lower() in ("timeout", "timed_out")):
        return "timeout"
    if finish == "content_filter" or (data.get("deepagent") and finish in ("ai_security_guard_input", "ai_security_guard_output")):
        return "content_filter"
    if data.get("deepagent"):
        if finish in ("aborted", "cancelled", "canceled"):
            return "aborted"
        if call["deepagent_error"]:
            return "error"
    if (status in ("error", "failed", "status_code_error") or finish in ("error", "failed")
            or (data.get("otel") and status == "2") or output.get("success") is False
            or output.get("isError") is True or output.get("error")):
        return "error"
    return None


def workbench_execution(data, *, summary):
    """Keep call identity and ordering without resolving archive bodies for the overview."""
    gdeclaw = data.get("gdeclaw")
    view = build_gdeclaw_view(data, hydrate=False) if summary and gdeclaw else execution_view(data)
    if data.get("deepagent"):
        agent_owner = {}
        ids = {call["span_id"] for call in view["calls"]}
        for call in view["calls"]:
            facts = call["facts"] = _deepagent_facts(call)
            if call.get("parent_id") and call["parent_id"] not in ids:
                facts["missing_parent"] = True
            parent = agent_owner.get(call["parent_id"])
            if call["kind"] == "AGENT":
                facts["entry"] = parent is None and not call["subagent"]
                agent_owner[call["span_id"]] = call["span_id"]
            else:
                agent_owner[call["span_id"]] = parent
            if call["kind"] == "LLM":
                messages = obj(call.get("input")).get("messages")
                facts["model_request"] = isinstance(messages, list) and bool(messages)
        for row in observed_tools(view["calls"]):
            facts = row["observation"]["facts"]
            facts.setdefault("tools", []).append(observation_summary(row) if not summary else {"name": row["name"]})
    for call in view["calls"]:
        if data.get("adapter_source"):
            messages = obj(call.get("input")).get("messages")
            call["has_request"] = call["kind"] == "LLM" and isinstance(messages, list) and bool(messages)
        call["recorded_issue"] = _recorded_issue(call, data)
        call.pop("deepagent_error", None)
    if gdeclaw:
        _event_labels(data, view["message_sources"])
        for call in view["calls"]:
            call["milestone"] = _gdeclaw_milestone(gdeclaw["records"], call)
    if data.get("otel"):
        for call in view["calls"]:
            call["has_agent_output"] = (not call["parent_id"] and call["kind"] in {"invoke_agent", "invoke_workflow"}
                                        and bool(decoded(call["output"])))
    if summary:
        view.pop("time_origin_unix_us", None)
        fields = ("span_id", "title", "kind", "duration_us", "recorded_issue")
        if data.get("adapter_source"):
            fields += ("parent_id", "has_request")
        if gdeclaw:
            fields += ("milestone", "parent_id")
        if data.get("otel"):
            fields += ("parent_id", "has_agent_output")
        if data.get("deepagent"):
            fields += ("facts", "finish_reason", "parent_id")
            for call in view["calls"]:
                if not call["facts"].get("entry"):
                    call["facts"].pop("reply", None)
        view["calls"] = [{key: call[key] for key in fields} for call in view["calls"]]
    return view


def _event_labels(data, mappings):
    """Attach recorded lifecycle facts to the UI mapping, independent of diagnosis text."""
    records = data["gdeclaw"]["records"]
    for link in mappings:
        number = mapped_record_number(data, link["step"])
        if number is None:
            continue
        event = records[number - 1]
        link["event_type"] = event["type"]
        info = event.get("data")
        if not isinstance(info, dict):
            continue
        execution = info.get("execution")
        if isinstance(execution, dict) and type(execution.get("exit_code")) is int:
            link["exit_code"] = execution["exit_code"]
        if event["type"].startswith("approval.") and isinstance(info.get("decision"), str):
            link["decision"] = info["decision"][:80]


def _gdeclaw_milestone(records, call):
    """Use only persisted index facts, never load bodies or infer delivery from success."""
    for number in call["records"]:
        event = records[number - 1]
        kind = event["type"]
        info = obj(event.get("data"))
        if kind == "message.observed" and obj(info.get("message")).get("role") == "user":
            return "user"
        if kind == "context.compaction.completed" and info.get("changed") is not False:
            return "compaction"
        if kind == "context.input_changed":
            before, after = info.get("before_count"), info.get("after_count")
            reason = info.get("reason")
            if (info.get("changed") is True or (before is not None and after is not None and before != after)
                    or reason and reason != "unknown"):
                return "context"
    return None
