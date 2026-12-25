"""Native spans and observations from OTLP and DeepAgent captures."""

from .agent_identity import is_subagent
from .deepagent_observations import observation_summary, observed_tools
from .diagnostic_content import decoded, http_status, model_choice, obj, payload
from .execution_model import Event, SourceRef, Span, StepSource, captured_span, execution
from .execution_view import public_view, recorded_issue
from .protocols.deepagent import agent_text, error_signal, file_metadata, span_error
from .protocols.otlp import INPUT, OUTPUT, SYSTEM, read_attributes, response_finish, wrapper_ids
from .sources import source_bundle
from .span_layout import span_display_layout


def deepagent_execution(data, hydrate=False):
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
    view = {
        "calls": calls,
        "message_sources": [{**source, "primary": True} for source in bundle["message_sources"]],
        # Some DeepAgent exports use a relative clock. Only expose an epoch-scale origin.
        "time_origin_unix_us": origin_us if 10**15 <= origin_us < 10**17 else None,
    }
    normalized = []
    for call in calls:
        raw = call["raw"]
        attrs = obj(raw.get("attributes")).copy()
        if call["kind"] == "LLM":
            model = obj(call["input"]).get("model") or attrs.get("gen_ai.model_name")
            if model:
                attrs.setdefault("gen_ai.request.model", model)
        elif call["kind"] == "AGENT" and raw.get("service_name"):
            attrs.setdefault("gen_ai.agent.name", raw["service_name"])
        resource = {"service.name": raw["service_name"]} if raw.get("service_name") else {}
        normalized.append(captured_span(
            call, (SourceRef(call["span_id"]),), view["time_origin_unix_us"], attributes=attrs,
            name=raw.get("span_name") if isinstance(raw.get("span_name"), str) else None, resource=resource,
        ))
    # A result in a later request is evidence of observation, never of a measured tool runtime.
    events = []
    for row in observed_tools(calls):
        events.append(Event(
            name="gen_ai.tool.message", span_id=row["owner"], evidence_kind="observed",
            source_refs=(SourceRef(row["request"]["span_id"], "/span_output"),
                         SourceRef(row["observation"]["span_id"], "/span_input")),
            attributes={"gen_ai.tool.call.id": row["tool_call_id"], "gen_ai.tool.name": row["name"],
                        "gen_ai.tool.call.arguments": row["arguments"], "gen_ai.tool.call.result": row["result"]},
        ))
    edges = (StepSource(**row, source_ref=SourceRef(row["span_id"], "/" + row["field"]
                        if row["field"] in ("span_input", "span_output") else "")) for row in view["message_sources"])
    return execution(data, bundle["trace_id"], view, normalized, events, edges=edges)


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


def deepagent_presentation(data, execution, summary):
    view = execution.as_view()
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
    for row in execution.observed_tools(view["calls"]):
        facts = row["observation"]["facts"]
        facts.setdefault("tools", []).append(observation_summary(row) if not summary else {"name": row["name"]})
    for call in view["calls"]:
        issue = recorded_issue(call)
        finish = str(call["finish_reason"]).lower().replace("-", "_")
        if issue != "timeout":
            if finish in ("ai_security_guard_input", "ai_security_guard_output"):
                issue = "content_filter"
            elif finish in ("aborted", "cancelled", "canceled"):
                issue = "aborted"
        error = call.pop("deepagent_error")
        call["recorded_issue"] = issue or ("error" if error else None)
        if summary and not call["facts"].get("entry"):
            call["facts"].pop("reply", None)
    return public_view(view, summary, "facts", "finish_reason", "parent_id")


def replayable_otel(attrs):
    if attrs.get("gen_ai.operation.name") in {"execute_tool", "invoke_agent", "invoke_workflow", "create_agent", "embeddings"}:
        return False
    inputs = decoded(attrs.get(INPUT))
    return isinstance(inputs, list) and bool(inputs)


def otel_execution(data, hydrate=False):
    spans = []
    for record in data["otel"]["spans"]:
        raw = record["span"]
        spans.append({
            "span_id": raw["spanId"].lower(),
            "parent_id": (raw.get("parentSpanId") or "").lower() or None,
            "start_time": int(raw["startTimeUnixNano"]),
            "end_time": int(raw["endTimeUnixNano"]),
            "raw": raw, "record": record,
        })
    calls, normalized, events, positions = [], [], [], {}
    for span, start, end, depth in span_display_layout(spans):
        raw = span["raw"]
        attrs = read_attributes(raw.get("attributes", []))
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
        key, record = span["span_id"], span["record"]
        positions[key] = {row["key"]: i for i, row in enumerate(raw.get("attributes", []))}
        normalized.append(Span(
            span_id=key, parent_span_id=span["parent_id"], name=calls[-1]["title"], kind=raw.get("kind"),
            start_time_unix_nano=span["start_time"], end_time_unix_nano=span["end_time"],
            status=status if isinstance(status, dict) else {}, attributes=attrs,
            resource=record.get("resource", {}), scope=record.get("scope", {}),
            links=tuple(raw["links"]) if isinstance(raw.get("links"), list) else (),
            source_refs=(SourceRef(key),), _packet=calls[-1],
        ))
        for index, event in enumerate(raw["events"] if isinstance(raw.get("events"), list) else ()):
            # Earlier import versions did not validate optional event data.
            if not isinstance(event, dict) or not isinstance(event.get("name"), str):
                continue
            try:
                timestamp = int(event["timeUnixNano"]) if "timeUnixNano" in event else None
                attributes = read_attributes(event.get("attributes", []))
            except (TypeError, ValueError, OverflowError):
                continue
            events.append(Event(
                span_id=key, name=event["name"], attributes=attributes,
                time_unix_nano=timestamp,
                source_refs=(SourceRef(key, f"/events/{index}"),),
            ))
    edges = []
    for message in data["messages"]:
        refs = message.get("source_refs") or []
        primary = next((ref for ref in refs if ref["attribute"] == "gen_ai.tool.call.result"), None)
        if primary is None and refs:
            primary = refs[0]
        for ref in refs:
            key, field = ref["span_id"].lower(), ref["attribute"]
            position = positions.get(key, {}).get(field)
            path = f"/attributes/{position}/value" if position is not None else ""
            edges.append(StepSource(message["step"], key, field, ref is primary,
                                    SourceRef(key, path), ref.get("message_index")))
    wrappers = wrapper_ids(edges)
    for call, span in zip(calls, normalized):
        call["has_request"] = span.span_id not in wrappers and replayable_otel(span.attributes)
    origin_ns = min((span["start_time"] for span in spans), default=0)
    view = {"calls": calls, "time_origin_unix_us": origin_ns // 1000 if spans else None}
    return execution(data, data["otel"]["trace_id"], view, normalized, events, edges=edges)


def otel_presentation(data, execution, summary):
    view = execution.as_view()
    for call in view["calls"]:
        call["recorded_issue"] = recorded_issue(call) or ("error" if str(call["status_code"]) == "2" else None)
        call["has_agent_output"] = (not call["parent_id"] and call["kind"] in {"invoke_agent", "invoke_workflow"}
                                    and bool(decoded(call["output"])))
    return public_view(view, summary, "parent_id", "has_agent_output")
