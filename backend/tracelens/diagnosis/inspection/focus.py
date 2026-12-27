"""Select counterevidence for a second read while preserving first-pass fragment IDs."""

import re
from collections import Counter

from .evidence import compact
from .passages import BREAKS
from .protocol import assistant_prose, result_fragment


REVIEW_BYTES = 44 * 1024
TERM = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]*[a-zA-Z0-9]|(?=([\u3400-\u9fff]{2}))")


def terms(text):
    return {(m[1] or m[0]).casefold() for m in TERM.finditer(BREAKS.sub("  ", text)) if m[1] or len(m[0]) >= 3}


def comparisons(wire, catalog, rows, proposals):
    """Re-present decisive excerpts together. Lexical overlap is never a verdict."""
    parts = {p["id"]: p for m in wire["messages"] for p in m["parts"]}
    results = {}
    for proposal in proposals:
        if proposal["basis"] not in {"unsupported_claim", "satisfied", "clarified"}:
            continue
        replies, receipts = [], []
        for key in proposal["evidence"]:
            frag = catalog[key]
            row = rows[frag.step]
            if not result_fragment(frag, row):
                continue
            if row["evidence_kind"] == "final_candidate" and row["role"] == "assistant":
                replies.append(key)
            elif row["evidence_kind"] == "receipt" and row["role"] == "tool":
                receipts.append(key)
        for reply in replies:
            selected = proposal.get("statement")
            text = parts[reply]["text"]
            if selected and selected not in text:
                continue
            anchors = terms(selected or text)
            for receipt in receipts:
                common = anchors & terms(parts[receipt]["text"])
                if len(common) >= 2:
                    rank = (bool(parts[receipt].get("answer_overlap")), bool(selected), len(common))
                    key = reply, receipt
                    if key not in results or results[key] < rank:
                        results[key] = rank
    ranked = sorted(results, key=results.get, reverse=True)[:3]
    return [{"reply": parts[reply], "receipt": parts[receipt]} for reply, receipt in ranked]


def action_choices(catalog, rows):
    """Bound the repair hint and preserve the original ID namespace."""
    choices = [key for key, frag in catalog.items() if frag.action]

    def priority(key):
        row = rows[catalog[key].step]
        return bool(row.get("child_call")), row["evidence_kind"] != "error"

    return sorted(choices, key=priority)[:24]


def review_packet(wire, catalog, rows, facts, proposals):
    """Use the full record when short or when required witnesses do not fit."""
    messages = wire["messages"]
    if len(compact(wire).encode()) <= REVIEW_BYTES:
        return wire, catalog
    cited = {key for p in proposals for key in p["evidence"]}
    required = set(cited)
    required.update(p["id"] for m in messages for p in m["parts"] if p.get("answer_overlap"))
    linked = set()
    for comparison in facts.get("scope_comparisons", ()):
        required.update((comparison["claim"], comparison["parameters"]))
        linked.update([comparison["call_step"], *comparison["receipt_steps"]])
    required.update(facts.get("enclosing_request", {}).values())
    required.update(facts.get("child_outputs", ()))
    for name in ("empty_results", "context_returns"):
        for pair in facts.get(name, ()):
            required.update(pair.values())
    for key, part in catalog.items():
        row = rows[part.step]
        kind = row["evidence_kind"]
        if (kind in {"request", "system"} or part.region in {"request", "system"}
                or (kind == "error" and part.action)
                or (kind == "final_candidate" and result_fragment(part, row))
                or part.step in linked):
            required.add(key)

    # Charge each row once, conservatively including its truncation flag. Keep
    # the original coverage for the initial pass and mark the smaller view.
    subset = {**wire, "messages": [], "review_subset": True}
    room = REVIEW_BYTES - len(compact(subset).encode())
    row_cost = {m["step"]: len(compact({**m, "parts": [], "truncated": True}).encode()) + 1 for m in messages}
    parts = {p["id"]: p for m in messages for p in m["parts"]}
    selected, started = set(), set()

    def include(key):
        nonlocal room
        if key in selected:
            return True
        step = catalog[key].step
        cost = len(compact(parts[key]).encode()) + 1 + (0 if step in started else row_cost[step])
        if cost > room:
            return False
        selected.add(key)
        started.add(step)
        room -= cost
        return True

    if not all(include(key) for key in required):
        return wire, catalog
    focus = {catalog[key].step for key in cited}
    related = {rows[i].get(field) for i in focus for field in ("request_step", "parent_step", "arguments_step")}
    # Sample the ends of each current operation before expanding individual
    # steps. One long cited payload should not crowd out alternative queries.
    priority, other = [], []
    for m in reversed(messages):
        keys = [p["id"] for p in m["parts"] if catalog[p["id"]].action]
        if not keys:
            continue
        if m["step"] in focus or m["step"] in related or m.get("request_step") in focus:
            priority.append(keys)
        elif m["evidence_kind"] in {"action", "receipt", "output"}:
            other.append(keys)
    for keys in priority + other:
        include(keys[0])
        include(keys[-1])
    for group in (priority, other):
        for index in range(1, max(map(len, group), default=0)):
            if room < 32:
                break
            for keys in group:
                if index < len(keys):
                    include(keys[index])
    for key in reversed(catalog):
        if room < 32:
            break
        include(key)
    for m in messages:
        keep = [p for p in m["parts"] if p["id"] in selected]
        if keep:
            subset["messages"].append(m if len(keep) == len(m["parts"]) else {**m, "parts": keep, "truncated": True})
    return subset, {key: part for key, part in catalog.items() if key in selected}


def delivery_context(wire, rows, catalog, trace):
    """Find separate main replies and candidate receipts anywhere in the visible execution."""
    earlier, replies, receipts = {}, {}, {}
    for message in wire["messages"]:
        row = rows[message["step"]]
        kind = row["evidence_kind"]
        for part in message["parts"]:
            key = part["id"]
            frag = catalog[key]
            if kind == "output" and assistant_prose(frag, row, trace.messages[frag.step]):
                earlier.setdefault(frag.step, []).append(part)
            elif result_fragment(frag, row):
                if kind == "final_candidate":
                    replies[key] = part
                elif kind == "receipt":
                    receipts[key] = part
    # Repeat only a bounded sample of full parts with their original IDs. Include
    # earlier main replies even when the last message is just a status update.
    hints = {}
    if earlier:
        turns = list(earlier.values())[-4:]
        hints["earlier_main_output"] = [p for group in turns for p in group[:max(2, 8 // len(turns))]]

    def anchors(part):
        text = part["text"]
        return terms(text) | set(re.findall(r"\d[\d.:,/-]{0,38}\d", text))

    receipt_terms = {key: anchors(p) for key, p in receipts.items()}
    frequency = Counter(term for tokens in receipt_terms.values() for term in tokens)
    pairs = {}
    for key, reply in replies.items():
        tokens = anchors(reply)
        for ref, words in receipt_terms.items():
            shared = sorted((w for w in tokens & words if frequency[w] <= 3), key=lambda w: (-len(w), w))
            if not shared or (len(shared) == 1 and len(shared[0]) < 4):
                continue
            score = sum(min(len(w), 16) / frequency[w] for w in shared)
            if ref not in pairs or pairs[ref][0] < score:
                pairs[ref] = (score, key, shared[:5])
    if pairs:
        hints["possible_support"] = [
            {"reply_id": pairs[ref][1], "receipt": receipts[ref], "shared": pairs[ref][2],
             "request_step": rows[catalog[ref].step].get("request_step")}
            for ref in sorted(pairs, key=lambda c: -pairs[c][0])[:6]
        ]
    # The audit can point to the complete original selection above, even
    # when a repeated excerpt would exceed this separate byte budget.
    for key in ("possible_support", "earlier_main_output"):
        while hints.get(key) and len(compact(hints).encode()) > 8192:
            hints[key].pop()
    return hints
