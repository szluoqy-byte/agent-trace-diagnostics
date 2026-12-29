"""Bound the prompt while preserving addressable, verbatim message excerpts."""

import json

from tracelens.diagnosis.evidence import evidence_field
from tracelens.trajectories.registry import prepare_failure_trace

from .fragments import message_packet
from .layout import has_action as has_action, step_layout
from .passages import receipt_passages


EXECUTION_BYTES = 96 * 1024
MESSAGE_BYTES = 88 * 1024
RUNTIME_BYTES = 8 * 1024
EXCERPT_CHARS = 2400


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


BACKGROUND = {"system", "history", "auxiliary", "observation"}


def priority_order(rows):
    """Protect the delivery and intent, then failures and their surrounding calls."""
    yield from (r["step"] for r in rows if r["evidence_kind"] == "final_candidate")
    requests = [r["step"] for r in rows if r["evidence_kind"] == "request"]
    if requests:
        yield requests[-1]
        yield requests[0]
    for row in reversed(rows):
        if row["evidence_kind"] == "error":
            i = row["step"]
            yield i
            if "request_step" in row:
                yield row["request_step"]
            if row.get("parent_step") is not None:
                yield row["parent_step"]
            if i:
                yield i - 1
            if i + 1 < len(rows):
                yield i + 1
    for row in reversed(rows):
        if row["evidence_kind"] not in BACKGROUND:
            yield row["step"]
            if "request_step" in row:
                yield row["request_step"]
            if row.get("parent_step") is not None:
                yield row["parent_step"]
    yield from reversed(range(len(rows)))


def excerpt(meta, body, limit, deferred, passage=None):
    """Keep offsets relative to the projected message, even for mixed request/output spans."""
    row = {**meta, "content": body}
    if deferred:
        row["truncated"] = True
    if passage and (len(body) <= limit or limit >= 3 * (passage[1] - passage[0])):
        row["passage_start"], row["passage_end"] = passage
    if len(body) > limit:
        if "passage_start" in row:
            left, right = passage
            remaining = limit - (right - left)
            head = min(left, remaining // 2)
            start = max(right, len(body) - remaining + head)
            row.update(content=body[:head], tail=body[start:], tail_start=start, truncated=True)
            return row
        head = limit // 2
        if "input_end" in meta:
            # Retain the generated text/error, plus context at both ends of
            # the request (often system constraints and the latest question).
            room = limit - (len(body) - meta["input_end"])
            head = min(head, max(meta["input_start"], (room + meta["input_start"]) // 2))
        start = len(body) - limit + head
        row.update(content=body[:head], tail=body[start:], tail_start=start, truncated=True)
    return row


def critical_gap(row, deferred):
    # A complete current output can coexist with a clipped request history.
    return deferred or not ("input_start" in row and row["input_start"] <= len(row["content"])
                            and "tail_start" in row and row["tail_start"] <= row["input_end"])


def select_messages(trace, snapshot, budget, passages=None, preferred=None):
    layout = step_layout(trace)
    if passages:
        for row in layout:
            # Keep operation identity for the recovery check. Avoid paying
            # twice for identical event names and tool layer labels.
            if row.get("layer") not in {"outer", "dispatch"} and (
                row.get("span_kind") == row.get("name") or
                (row.get("layer") == "tool" and row.get("span_kind") == "TOOL")
            ):
                row.pop("span_kind", None)
    deferred = set((snapshot or {}).get("deferred_steps", ()))
    selected, costs = {}, {}
    remaining = budget - 2
    order = list(dict.fromkeys(priority_order(layout)))
    if preferred:
        order.sort(key=lambda i: i not in preferred)
    critical = [i for i in order if layout[i]["evidence_kind"] not in BACKGROUND]
    background = [i for i in order if layout[i]["evidence_kind"] in BACKGROUND]

    def include(step, cap):
        nonlocal remaining
        body = trace.messages[step].content
        available = remaining + costs.get(step, 0)
        if available < 64:
            return
        meta = layout[step]
        if "input_end" in meta:
            allowance = 3200 if meta.get("regions") else 800
            cap = min(cap, len(body) - meta["input_end"] + meta["input_start"] + allowance)
        limit = min(cap, len(body), available)
        while True:
            row = excerpt(meta, body, limit, step in deferred, (passages or {}).get(step))
            # Keep both the raw excerpt and the IDs, regions and JSON escaping
            # actually sent within the same cap. Reprice only the changing row.
            wire = message_packet(trace.messages[step], row)
            cost = max(len(compact(row).encode()), len(compact(wire).encode())) + 1
            if step in costs and cost <= costs[step]:
                return
            if cost <= available:
                selected[step], costs[step], remaining = row, cost, available - cost
                return
            if limit <= 256:
                return
            limit = max(256, int(limit * available / cost) - 16)

    # Two passes keep a huge successful receipt from displacing all the calls
    # that explain it. Spend spare space on complete bodies before background.
    for step in critical:
        kind = layout[step]["evidence_kind"]
        cap = {"final_candidate": 16000, "request": 6500, "error": 3200}.get(kind, 1100)
        if passages and step in passages:
            start, end = passages[step]
            cap += end - start
        include(step, cap)
    for step in critical:
        if step in selected and "tail_start" in selected[step] and remaining > 128:
            include(step, 16000)
    for step in sorted(background, key=lambda i: not (
        layout[i]["evidence_kind"] == "system" or layout[i].get("regions")
    )):
        meta = layout[step]
        include(step, 2400 if meta["evidence_kind"] == "system" or meta.get("regions") else 640)
    missing = len(layout) - len(selected)
    truncated = sum("truncated" in r for r in selected.values())
    limited = bool(missing or truncated)
    critical_limited = limited and any(
        i not in selected or ("truncated" in selected[i] and critical_gap(selected[i], i in deferred))
        for i in critical
    )
    return [selected[i] for i in sorted(selected)], truncated, limited, critical_limited


def execution_input(trace, snapshot, passages=None, preferred=None, *, message_budget=MESSAGE_BYTES):
    runtime, remaining = [], RUNTIME_BYTES - 2
    limited = len(trace.task_description) > EXCERPT_CHARS and not any(
        m.role == "user" and m.content == trace.task_description for m in trace.messages)
    for item in trace.runtime_inputs:
        row = {"kind": item.kind, "available_from": item.available_from, "content": item.content[:EXCERPT_CHARS]}
        if len(item.content) > EXCERPT_CHARS:
            row["truncated"] = True
            limited = True
        size = len(compact(row).encode()) + 1
        if size > remaining:
            limited = True
            break
        runtime.append(row)
        remaining -= size
    task = trace.task_description[:EXCERPT_CHARS]
    # Leave headroom for the coverage record and JSON envelope.
    budget = EXECUTION_BYTES - len(compact([task, runtime]).encode()) - 512
    messages, truncated, excerpted, critical = select_messages(
        trace, snapshot, min(message_budget, budget), passages, preferred)
    coverage = {"total_steps": len(trace.messages), "included_steps": len(messages), "truncated_steps": truncated,
                "limited": limited or excerpted}
    if coverage["limited"]:
        coverage["critical_limited"] = limited or critical
    return {"task_description": task, "runtime_inputs": runtime,
            "messages": messages, "coverage": coverage}


def prepare(trace):
    # Do not feed non-linear call indexes to a model as if they formed a conversation.
    if trace.linear_error:
        return trace, None, None
    projected, snapshot = prepare_failure_trace(trace)
    execution = execution_input(projected, snapshot)
    enriched, updated, passages = receipt_passages(projected, snapshot, execution)
    if passages:
        before = {r["step"] for r in execution["messages"]}
        expanded = execution_input(enriched, updated, passages, before)
        after = {r["step"] for r in expanded["messages"]}
        shown = {r["step"] for r in expanded["messages"] if "passage_start" in r}
        if before <= after and passages.keys() <= shown:
            return enriched, updated, expanded
    return projected, snapshot, execution


def citation(trace, rows, ref):
    """Require the *sent* fragment at the exact step, even if omitted text contains the quote."""
    row = rows.get(ref.step)
    if not row or not ref.quote.strip():
        raise ValueError("invalid evidence")
    message = trace.messages[ref.step]
    start = row["content"].find(ref.quote)
    if start < 0 and "passage_start" in row:
        start = message.content.find(ref.quote, row["passage_start"], row["passage_end"])
    if start < 0:
        tail = row.get("tail", "")
        offset = tail.find(ref.quote)
        if offset < 0:
            raise ValueError("invalid evidence")
        start = len(message.content) - len(tail) + offset
    end = start + len(ref.quote)
    return {"step": ref.step, "quote": ref.quote, "start": start, "end": end, "matched": True,
            "original_matched": True, "source_kind": "original", **evidence_field(message, start, end)}
