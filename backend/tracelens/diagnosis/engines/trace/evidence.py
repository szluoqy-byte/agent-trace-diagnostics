"""Build a bounded evidence bank from captured tool interactions."""

import json

from tracelens.trajectories.adapters.deepagent import decoded, obj, payload
from tracelens.trajectories.adapters.gdeclaw import blob_count, tool_evidence_result
from tracelens.trajectories.adapters.gdeclaw_blobs import ArchiveBodyLimit, UNAVAILABLE
from tracelens.trajectories.adapters.otel_genai import _attributes
from tracelens.trajectories.execution_view import execution_view
from tracelens.trajectories.gdeclaw_reader import read_gdeclaw
from tracelens.trajectories.gdeclaw_view import build_gdeclaw_view, payload_field


from .delivery import AGENT_KINDS, observed_delivery, tool_kind


MAX_TOOL_CALLS = 32
GDECLAW_TOOL_EVIDENCE_VERSION = "gdeclaw-tool-evidence-v2"


def tool_attributes(call, *, otel):
    raw = call["raw"]
    return _attributes(raw.get("attributes") or []) if otel else obj(raw.get("attributes"))


def tool_failed(call, attrs, output):
    response = output if isinstance(output, dict) else {}
    http_status = attrs.get("http.response.status_code", attrs.get("http.status_code", ""))
    return (
        str(call["status_code"]).lower() in {"2", "error", "status_code_error", "failed"}
        or str(call["finish_reason"]).lower().replace("-", "_") in {"error", "failed", "timeout", "content_filter"}
        or attrs.get("success") is False or bool(attrs.get("error.type") or attrs.get("error.message"))
        or (str(http_status).isdigit() and int(http_status) >= 400)
        or response.get("success") is False or response.get("isError") is True or bool(response.get("error"))
    )


def after(previous, following):
    end, start = previous["end_offset_us"], following["start_offset_us"]
    if end is not None and start is not None:
        return start >= end
    end, start = previous.get("end_order"), following.get("start_order")
    return end is not None and start is not None and start > end


def preview(value, limit):
    if value is None:
        return None, False
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return (text[:limit], len(text) > limit) if text.strip() else (None, False)


def build_evidence(trace):
    data = trace.model_dump()
    if (source := data.get("gdeclaw")) and source.get("archive"):
        with read_gdeclaw(source) as reader:
            return build_from_calls(trace, build_gdeclaw_view(data, hydrate=False), reader)
    return build_from_calls(trace, execution_view(data))


def gdeclaw_tool_selection(calls, scopes):
    tools = [call for call in calls if tool_kind(call)]
    failures = [call for call in tools if tool_failed(call, {}, call["output"])]
    ordered = {call["span_id"]: None for call in failures[:MAX_TOOL_CALLS]}
    for failed in failures[:MAX_TOOL_CALLS]:
        later = [call for call in tools if after(failed, call)
                 and scopes[failed["span_id"]] == scopes[call["span_id"]]
                 and (call["has_output"] or tool_failed(call, {}, call["output"]))]
        if later and len(ordered) < MAX_TOOL_CALLS:
            followup = next((call for call in later if call["title"] == failed["title"]), later[0])
            ordered[followup["span_id"]] = None
    for call in sorted(tools, key=lambda call: not (call["has_input"] and call["has_output"])):
        if len(ordered) >= MAX_TOOL_CALLS:
            break
        ordered[call["span_id"]] = None
    return ordered


def tool_payload(call, reader):
    fields = {"input", "arguments", "response", "output", "result", "tool_name", "state"}
    try:
        captured = [reader.event(number, fields, follow_messages=False)[0] for number in call["records"]]
    except ArchiveBodyLimit:
        missing = {UNAVAILABLE: "size_limit"}
        output = missing if call["has_output"] else None
        return missing if call["has_input"] else None, output, output
    args = decoded(payload_field(captured, "input", "arguments"))
    for record in reversed(captured):
        value = payload_field((record,), "response", "output", "result")
        if value is not None:
            output = decoded(value)
            data = obj(record.get("data"))
            return args, output, tool_evidence_result(output, name=data.get("tool_name"), state=data.get("state"))
    return args, None, None


def build_from_calls(trace, view, reader=None):
    calls = view["calls"]
    by_span = {call["span_id"]: call for call in calls}
    steps = {}
    for source in view["message_sources"]:
        if source["primary"]:
            # A span can supply several messages. Keep its first mapped step.
            steps.setdefault(source["span_id"], source["step"])

    def location(call, number):
        return {"span_id": call["span_id"], "step": steps.get(call["span_id"]),
                "call_number": number, "title": call["title"]}

    locations = {call["span_id"]: location(call, index) for index, call in enumerate(calls, 1)}
    # The normalized call view orders known parents before their children.
    scopes = {}
    for call in calls:
        span_id, parent = call["span_id"], call["parent_id"]
        parent_call = by_span.get(parent)
        scopes[span_id] = (parent if parent_call and str(parent_call["kind"]).upper() in AGENT_KINDS
                           else scopes.get(parent))
    selection = gdeclaw_tool_selection(calls, scopes) if reader is not None else None
    identified = observed_delivery(trace, calls, by_span, scopes, reader)
    answer, answer_partial = preview(identified.text, 2000)
    delivery = identified.source if answer else None
    answer_id = "delivery" if delivery else None
    rows, records = {}, {}
    complete, failures = [], []
    coverage = {"missing_arguments": 0, "missing_result": 0, "partial_payload": 0,
                "truncated_payload": 0, "unavailable_payload": 0,
                "delivery": "partial" if answer_partial else "available" if delivery else "missing"}
    if selection is not None:
        coverage["unexpanded_payload"] = 0
    for call in calls:
        if not tool_kind(call):
            continue
        key = f"T{len(rows) + 1}"
        attrs = tool_attributes(call, otel=trace.otel is not None)
        name = attrs.get("gen_ai.tool.name") or attrs.get("tool.name") or call["title"]
        if selection is not None and call["span_id"] not in selection:
            failed = tool_failed(call, attrs, call["output"])
            if failed:
                failures.append(key)
            records[key] = call
            rows[key] = {"tool": str(name)[:160], "arguments": None, "result": None, "error_recorded": failed,
                         "duration_ms": None, "content_truncated": True}
            coverage["missing_arguments"] += not call["has_input"]
            coverage["missing_result"] += not call["has_output"]
            coverage["unexpanded_payload"] += 1
            continue
        if reader is not None:
            args, output, result_evidence = tool_payload(call, reader)
        else:
            args, output = map(decoded, (call["input"], call["output"]))
            result_evidence = tool_evidence_result(output) if trace.gdeclaw else output
        failed = tool_failed(call, attrs, output)
        arguments, input_partial = preview(payload(args), 650)
        result, output_partial = preview(payload(result_evidence), 950)
        unavailable = bool(trace.gdeclaw and (blob_count(args) or blob_count(result_evidence)))
        truncated = input_partial or output_partial
        partial = unavailable or truncated
        coverage["missing_arguments"] += arguments is None
        coverage["missing_result"] += result is None
        coverage["partial_payload"] += partial
        coverage["unavailable_payload"] += unavailable
        coverage["truncated_payload"] += truncated and not unavailable
        if arguments is not None and result is not None and not partial:
            complete.append(key)
        if failed:
            failures.append(key)
        records[key] = call
        rows[key] = {"tool": str(name)[:160], "arguments": arguments, "result": result, "error_recorded": failed,
                     "duration_ms": round(call["duration_us"] / 1000, 2) if call["duration_us"] is not None else None,
                     "content_truncated": partial}
    if delivery:
        records[answer_id] = delivery

    def relevant(failed, candidate):
        prior, later = records[failed], records[candidate]
        if candidate == answer_id:
            if prior.get("end_order") is not None and later.get("end_order") is not None:
                return later["end_order"] > prior["end_order"]
            return (prior["end_offset_us"] is not None and later["end_offset_us"] is not None
                    and later["end_offset_us"] > prior["end_offset_us"])
        return (scopes.get(prior["span_id"]) == scopes.get(later["span_id"]) and after(prior, later)
                and (rows[candidate]["result"] is not None or rows[candidate]["error_recorded"]
                     or (selection is not None and later["has_output"])))

    # Protect anomalies across the full trace, then their follow-ups. Fill the
    # remaining budget with complete calls before incomplete payloads.
    if selection is None:
        selected = dict.fromkeys(failures[:MAX_TOOL_CALLS])
    else:
        selected = {key: None for key, call in records.items() if call["span_id"] in selection and key != answer_id}
    selected_failures = tuple(selected)
    followups = {key: [candidate for candidate in records if candidate != key and relevant(key, candidate)]
                 for key in selected_failures}
    for key, candidates in followups.items() if selection is None else ():
        later_tools = [candidate for candidate in candidates if candidate != answer_id]
        if later_tools and len(selected) < MAX_TOOL_CALLS:
            closest = next((candidate for candidate in later_tools
                            if rows[candidate]["tool"] == rows[key]["tool"]), later_tools[0])
            selected[closest] = None
    for key in (*complete, *rows) if selection is None else ():
        if len(selected) >= MAX_TOOL_CALLS:
            break
        selected[key] = None

    if delivery and identified.step is not None:
        locations[delivery["span_id"]] = {**locations[delivery["span_id"]], "step": identified.step}
    source = locations[identified.source["span_id"]] if identified.source else None
    if source is not None and identified.step is not None:
        source = {**source, "step": identified.step}
    allowed = set(selected)
    if delivery:
        allowed.add(answer_id)
    references = {key: locations[call["span_id"]] for key, call in records.items() if key in allowed}
    later = {}
    skipped = []
    for key in failures:
        candidates = followups.get(key)
        included = [candidate for candidate in candidates or [] if candidate in allowed]
        if candidates is None or (candidates and not included):
            skipped.append(locations[records[key]["span_id"]])
        else:
            later[key] = included
    eligible = [key for key in complete if key in selected]
    coverage.update(inspected_calls=len(rows) - coverage.get("unexpanded_payload", 0),
                    complete_calls=len(complete), outside_budget=len(complete) - len(eligible))
    return {
        "goal": trace.task_description[:1500],
        "final_delivery": {"id": answer_id, "text": answer, "truncated": answer_partial} if delivery else None,
        "tool_calls": {key: row for key, row in rows.items() if key in selected},
        "efficiency_candidates": eligible,
        "recovery_candidates": later,
    }, references, {
        "tools": len(rows), "observable": len(rows) - coverage["missing_result"], "errors": len(failures),
        "efficiency_coverage": coverage, "skipped_recoveries": skipped,
        "delivery": {"reason": identified.reason, "evidence": source},
        "complete_context": bool(delivery and not answer_partial and 0 < len(trace.task_description.strip()) <= 1500),
    }
