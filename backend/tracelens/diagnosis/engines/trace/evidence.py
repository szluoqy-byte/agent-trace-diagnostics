"""Budget, sample and link process evidence without interpreting source packets."""

import json

from tracelens.trajectories.quality_evidence import QualitySource, ToolPayload, open_quality_source, tool_failed


MIN_TOOL_CALL_BUDGET = 32
MAX_EVIDENCE_BYTES = 16 * 1024


def tool_call_budget(total):
    budget = MIN_TOOL_CALL_BUDGET
    while budget * 2 <= total:
        budget *= 2
    return budget


def evidence_json(evidence):
    return json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))


def evidence_bytes(evidence):
    return len(evidence_json(evidence).encode("utf-8"))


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


def tool_row(key, observation: ToolPayload, *, context):
    arguments, result = payload_text(observation.arguments), payload_text(observation.result)
    unavailable = observation.unavailable
    row = {"tool": str(observation.name)[:160], "arguments": arguments, "result": result,
           "error_recorded": observation.failed, "content_truncated": unavailable}
    if observation.execution:
        row["execution"] = observation.execution
    if arguments is not None and result is not None and not unavailable:
        goal, delivery = context
        if len(arguments) + len(result) <= MAX_EVIDENCE_BYTES and evidence_bytes(
            assessment_input(goal, delivery, {key: row}, efficiency=[key])
        ) <= MAX_EVIDENCE_BYTES:
            return row, True, False
        row["content_truncated"] = True
    return preview_row(row), False, unavailable


def build_evidence(trace):
    with open_quality_source(trace) as source:
        return build_from_calls(trace, source)


def lazy_tool_selection(tools, scopes, budget):
    failures = [call for call in tools if tool_failed(call, call["output"])]
    ordered = {call["span_id"]: None for call in failures[:budget]}
    for failed in failures[:budget]:
        if len(ordered) >= budget:
            break
        later = [call for call in tools if after(failed, call)
                 and scopes[failed["span_id"]] == scopes[call["span_id"]]
                 and (call["has_output"] or tool_failed(call, call["output"]))]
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


def build_from_calls(trace, source: QualitySource):
    tools, scopes, locations = source.tools, source.scopes, source.locations
    budget = tool_call_budget(len(tools))
    selection = lazy_tool_selection(tools, scopes, budget) if source.lazy else None
    identified = source.delivery()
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
        if selection is not None and call["span_id"] not in selection:
            failed = tool_failed(call, call["output"])
            if failed:
                failures.append(key)
            records[key] = call
            rows[key] = {"tool": str(call["title"])[:160], "arguments": None, "result": None,
                         "error_recorded": failed, "content_truncated": True}
            coverage["missing_arguments"] += not call["has_input"]
            coverage["missing_result"] += not call["has_output"]
            coverage["unexpanded_payload"] += 1
            continue
        observation = source.read_tool(call)
        failed = observation.failed
        row, is_complete, unavailable = tool_row(key, observation, context=(goal, final_delivery))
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
            return source.ended_after(later, prior)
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
    origin = locations[identified.source["span_id"]] if identified.source else None
    if origin is not None and identified.step is not None:
        origin = {**origin, "step": identified.step}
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
        "delivery": {"reason": identified.reason, "evidence": origin},
        "complete_context": bool(delivery and not answer_partial and 0 < len(trace.task_description.strip()) <= 1500),
    }
