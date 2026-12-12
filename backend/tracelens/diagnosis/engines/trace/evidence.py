"""Build a bounded evidence bank from captured tool interactions."""

import json

from tracelens.trajectories.adapters.deepagent import decoded, obj, payload
from tracelens.trajectories.diagnostic_content import http_status
from tracelens.trajectories.adapters.gdeclaw import blob_count, execution_failed, tool_evidence_result
from tracelens.trajectories.adapters.gdeclaw_blobs import ArchiveBodyLimit, UNAVAILABLE
from tracelens.trajectories.adapters.otel_genai import _attributes
from tracelens.trajectories.execution_view import execution_view
from tracelens.trajectories.deepagent_observations import observed_tools
from tracelens.trajectories.gdeclaw_reader import read_gdeclaw
from tracelens.trajectories.gdeclaw_view import build_gdeclaw_view, payload_field


from .delivery import AGENT_KINDS, observed_delivery, tool_kind


MIN_TOOL_CALL_BUDGET = 32
MAX_EVIDENCE_BYTES = 16 * 1024
GDECLAW_TOOL_EVIDENCE_VERSION = "gdeclaw-tool-evidence-v6"
TOOL_PAYLOAD_FIELDS = {"input", "arguments", "response", "output", "result"}
EXECUTION_SIGNALS = ("status", "timed_out", "exit_code", "signal")


def tool_call_budget(total):
    budget = MIN_TOOL_CALL_BUDGET
    while budget * 2 <= total:
        budget *= 2
    return budget


def evidence_json(evidence):
    return json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))


def evidence_bytes(evidence):
    return len(evidence_json(evidence).encode("utf-8"))


def tool_attributes(call, *, otel):
    raw = call["raw"]
    return _attributes(raw.get("attributes") or []) if otel else obj(raw.get("attributes"))


def tool_failed(call, attrs, output, execution=None):
    response = output if isinstance(output, dict) else {}
    return (
        call.get("deepagent_error") or str(call["status_code"]).lower() in {"2", "error", "status_code_error", "failed"}
        or str(call["finish_reason"]).lower().replace("-", "_") in {"error", "failed", "timeout", "content_filter"}
        or attrs.get("success") is False or bool(attrs.get("error.type") or attrs.get("error.message"))
        or (http_status(attrs) or 0) >= 400
        or response.get("success") is False or response.get("isError") is True or bool(response.get("error"))
        or execution_failed(execution or {})
    )


def after(previous, following):
    end, start = previous["end_offset_us"], following["start_offset_us"]
    if end is not None and start is not None:
        return start >= end
    end, start = previous.get("end_order"), following.get("start_order")
    return end is not None and start is not None and start > end


def payload_text(value):
    text = value if isinstance(value, str) else evidence_json(value) if value is not None else ""
    return text if text.strip() else None


def preview_row(row):
    arguments, result = row["arguments"], row["result"]
    if (arguments is None or len(arguments) <= 650) and (result is None or len(result) <= 950):
        return row
    return {**row, "arguments": arguments[:650] if arguments is not None else None,
            "result": result[:950] if result is not None else None, "content_truncated": True}


def assessment_input(goal, delivery, calls, *, efficiency=(), recovery=None):
    return {"goal": goal, "final_delivery": delivery, "tool_calls": calls,
            "efficiency_candidates": list(efficiency), "recovery_candidates": recovery or {}}


def tool_row(key, name, args, result_evidence, failed, *, context, gdeclaw, execution):
    arguments, result = (payload_text(payload(value)) for value in (args, result_evidence))
    unavailable = bool(gdeclaw and (blob_count(args) or blob_count(result_evidence)))
    row = {"tool": str(name)[:160], "arguments": arguments, "result": result,
           "error_recorded": failed, "content_truncated": unavailable}
    if execution:
        row["execution"] = execution
    if arguments is not None and result is not None and not unavailable:
        goal, delivery = context
        if len(arguments) + len(result) <= MAX_EVIDENCE_BYTES and evidence_bytes(
            assessment_input(goal, delivery, {key: row}, efficiency=[key])
        ) <= MAX_EVIDENCE_BYTES:
            return row, True, False
        row["content_truncated"] = True
    return preview_row(row), False, unavailable


def build_evidence(trace):
    data = trace.model_dump()
    if (source := data.get("gdeclaw")) and source.get("archive"):
        with read_gdeclaw(source) as reader:
            return build_from_calls(trace, build_gdeclaw_view(data, hydrate=False), reader)
    return build_from_calls(trace, execution_view(data))


def execution_signals(execution):
    data = obj(execution)
    return {key: data[key] for key in EXECUTION_SIGNALS if type(data.get(key)) in (str, int, bool)}


def span_execution(attrs):
    """Keep execution signals separate from the result observed by the caller."""
    code = http_status(attrs)
    signals = {"http_status": code} if code is not None and code >= 400 else {}
    if isinstance(kind := attrs.get("error.type"), str) and kind:
        signals["error_type"] = kind[:120]
    return signals


def gdeclaw_tool_selection(tools, scopes, budget):
    failures = [call for call in tools if tool_failed(call, {}, call["output"])]
    ordered = {call["span_id"]: None for call in failures[:budget]}
    for failed in failures[:budget]:
        if len(ordered) >= budget:
            break
        later = [call for call in tools if after(failed, call)
                 and scopes[failed["span_id"]] == scopes[call["span_id"]]
                 and (call["has_output"] or tool_failed(call, {}, call["output"]))]
        if later:
            followup = next((call for call in later if call["title"] == failed["title"]), later[0])
            ordered[followup["span_id"]] = None
    # After failures and recovery context, cover the entire run including the final actions.
    for complete in (True, False):
        pool = [call["span_id"] for call in tools if call["span_id"] not in ordered
                and bool(call["has_input"] and call["has_output"]) == complete]
        # Keep a contiguous prefix for adjacent retries, then spread the rest to the tail.
        prefix = min(len(pool), (budget - len(ordered)) // 2)
        ordered.update(dict.fromkeys(pool[:prefix]))
        pool = pool[prefix:]
        slots = min(len(pool), budget - len(ordered))
        for index in range(slots):
            position = round(index * (len(pool) - 1) / (slots - 1)) if slots > 1 else len(pool) - 1
            ordered[pool[position]] = None
    return ordered


def tool_payload(call, reader):
    fields = TOOL_PAYLOAD_FIELDS | {"tool_name", "state", "execution"}
    captured = []
    try:
        for number in call["records"]:
            record = reader.raw(number)
            data = obj(record.get("data")).copy()
            for key in TOOL_PAYLOAD_FIELDS & data.keys():
                value = decoded(data[key])
                if isinstance(value, (dict, list)):
                    data[key] = value
            captured.append(reader.event(number, fields, record={**record, "data": data})[0])
    except ArchiveBodyLimit:
        missing = {UNAVAILABLE: "size_limit"}
        output = missing if call["has_output"] else None
        return missing if call["has_input"] else None, output, output, None
    args = decoded(payload_field(captured, "input", "arguments"))
    execution = execution_signals(payload_field(reversed(captured), "execution"))
    for record in reversed(captured):
        value = payload_field((record,), "response", "output", "result")
        if value is not None:
            output = decoded(value)
            data = obj(record.get("data"))
            result = tool_evidence_result(output, name=data.get("tool_name"), state=data.get("state"), execution=execution)
            return args, output, result, execution
    return args, None, None, execution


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
    tools = [call for call in calls if tool_kind(call)]
    if trace.deepagent:
        # These bounds describe the evidence interval, not an inferred tool runtime.
        for index, row in enumerate(observed_tools(calls)):
            source = row["observation"]
            key = ("observed", index)
            scopes[key] = row["owner"]
            locations[key] = {**locations[source["span_id"]], "title": row["name"]}
            tools.append({"span_id": key, "title": row["name"], "kind": "TOOL", "raw": {},
                          "input": row["arguments"], "output": row["result"], "status_code": None,
                          "finish_reason": None, "start_offset_us": row["request"]["end_offset_us"],
                          "end_offset_us": source["start_offset_us"]})
        tools.sort(key=lambda call: call["start_offset_us"] if call["start_offset_us"] is not None else float("inf"))
    budget = tool_call_budget(len(tools))
    selection = gdeclaw_tool_selection(tools, scopes, budget) if reader is not None else None
    identified = observed_delivery(trace, calls, by_span, scopes, reader)
    delivery_text = payload_text(identified.text) or ""
    answer, answer_partial = delivery_text[:2000], len(delivery_text) > 2000
    delivery = identified.source if answer else None
    answer_id = "delivery" if delivery else None
    goal = trace.task_description[:1500]
    final_delivery = {"id": answer_id, "text": answer, "truncated": answer_partial} if delivery else None
    rows, records = {}, {}
    complete, failures = [], []
    coverage = {"missing_arguments": 0, "missing_result": 0, "partial_payload": 0,
                "truncated_payload": 0, "unavailable_payload": 0,
                "delivery": "partial" if answer_partial else "available" if delivery else "missing"}
    if selection is not None:
        coverage["unexpanded_payload"] = 0
    for call in tools:
        key = f"T{len(rows) + 1}"
        attrs = tool_attributes(call, otel=trace.otel is not None)
        name = attrs.get("gen_ai.tool.name") or attrs.get("tool.name") or call["title"]
        if selection is not None and call["span_id"] not in selection:
            failed = tool_failed(call, attrs, call["output"])
            if failed:
                failures.append(key)
            records[key] = call
            rows[key] = {"tool": str(name)[:160], "arguments": None, "result": None,
                         "error_recorded": failed, "content_truncated": True}
            coverage["missing_arguments"] += not call["has_input"]
            coverage["missing_result"] += not call["has_output"]
            coverage["unexpanded_payload"] += 1
            continue
        if reader is not None:
            args, output, result_evidence, execution = tool_payload(call, reader)
        else:
            args, output = map(decoded, (call["input"], call["output"]))
            execution = execution_signals(payload_field(reversed(call["raw"]["records"]), "execution")) if trace.gdeclaw else None
            result_evidence = tool_evidence_result(output, execution=execution) if trace.gdeclaw else output
        if trace.deepagent or trace.otel:
            execution = span_execution(attrs)
        failed = tool_failed(call, attrs, output, execution)
        row, is_complete, unavailable = tool_row(key, name, args, result_evidence, failed,
                                                 context=(goal, final_delivery), gdeclaw=trace.gdeclaw is not None,
                                                 execution=execution)
        partial = row["content_truncated"]
        coverage["missing_arguments"] += row["arguments"] is None
        coverage["missing_result"] += row["result"] is None
        coverage["partial_payload"] += partial
        coverage["unavailable_payload"] += unavailable
        coverage["truncated_payload"] += partial and not unavailable
        if is_complete:
            complete.append(key)
        if failed:
            failures.append(key)
        records[key] = call
        rows[key] = row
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
        selected = dict.fromkeys(failures[:budget])
    else:
        selected = {key: None for key, call in records.items() if call["span_id"] in selection and key != answer_id}
    selected_failures = [key for key in failures if key in selected]
    followups = {key: [candidate for candidate in records if candidate != key and relevant(key, candidate)]
                 for key in selected_failures}
    for key, candidates in followups.items() if selection is None else ():
        later_tools = [candidate for candidate in candidates if candidate != answer_id]
        if later_tools and len(selected) < budget:
            closest = next((candidate for candidate in later_tools
                            if rows[candidate]["tool"] == rows[key]["tool"]), later_tools[0])
            selected[closest] = None
    for key in (*complete, *rows) if selection is None else ():
        if len(selected) >= budget:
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
    evidence = assessment_input(goal, final_delivery, {key: row for key, row in rows.items() if key in selected},
                                efficiency=eligible, recovery=later)
    return evidence, references, {
        "tools": len(rows), "observable": len(rows) - coverage["missing_result"], "errors": len(failures),
        "efficiency_coverage": coverage, "skipped_recoveries": skipped,
        "delivery": {"reason": identified.reason, "evidence": source},
        "complete_context": bool(delivery and not answer_partial and 0 < len(trace.task_description.strip()) <= 1500),
    }
