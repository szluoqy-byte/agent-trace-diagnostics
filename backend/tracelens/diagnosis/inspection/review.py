"""Challenge consequential judgments against the same evidence, never the business labels."""

from collections import Counter

from tracelens.trajectories.diagnostic_content import obj

from .facts import ancestors
from .protocol import decode, positions, resolve, result_fragment


def review_input(accepted, rows, catalog, coverage, facts=None):
    """A direct failure without a reply and an uneventful answer need no second call."""
    candidates = {k: c for k, c in accepted.items() if "basis" in c}
    kinds = {r["evidence_kind"] for r in rows.values() if not r.get("child_call")}
    if not candidates:
        return []
    needs_review = any(
        c["basis"] not in {"main_failure", "satisfied"}
        or (c["basis"] == "main_failure" and "final_candidate" in kinds)
        or (c["basis"] == "satisfied" and (kinds & {"error", "receipt"} or coverage.get("critical_limited")))
        for c in candidates.values()
    )
    if not needs_review and not (facts and (
        facts.get("scope_comparisons") or facts.get("enclosing_request") or facts.get("empty_results")
    )):
        return []
    ids = {(frag.step, frag.start, frag.end): key for key, frag in catalog.items()}
    return [{"slot": slot, "basis": c["basis"], "title": c["title"], "reason": c["reason"],
             **({"statement": c["statement"]["quote"]} if "statement" in c else {}),
             "evidence": [ids[e["step"], e["start"], e["end"]] for e in c["evidence"]]}
            for slot, c in candidates.items()]


def critical_errors(rows):
    final = next((row for row in rows.values() if row["evidence_kind"] == "final_candidate"), None)
    parents = {r["step"] for r in ancestors(final, rows)} if final else set()
    errors = []
    for row in rows.values():
        if row["evidence_kind"] != "error" or row.get("child_call"):
            continue
        # A separate branch is not the envelope carrying the generated
        # answer. Keep the conservative guard for unknown parentage.
        sibling = row["step"] not in parents and row.get("parent_step") in parents
        if row.get("layer") == "dispatch" or (row.get("layer") == "outer" and not sibling):
            errors.append(row)
    return errors


def visible_target(row):
    """Only compare explicit, visible routing fields. No raw call data enters the prompt."""
    if "input_start" not in row or row["input_end"] > len(row["content"]):
        return {}
    request = obj(row["content"][row["input_start"]:row["input_end"]])
    return {k: request[k] for k in ("target", "destination", "recipient", "channel", "path", "method", "operation")
            if request.get(k)}


def independent_receipt(error, row, rows):
    if (row.get("layer") != error.get("layer") or row.get("child_call")
            or row["evidence_kind"] not in {"receipt", "output", "final_candidate"}):
        return False
    for field in ("name", "span_kind"):
        if error.get(field) and error[field] != row.get(field):
            return False
    destination = visible_target(row)
    if any(destination.get(k) != value for k, value in visible_target(error).items()):
        return False
    if error.get("end_offset_us") is not None and row.get("start_offset_us") is not None:
        if row["start_offset_us"] < error["end_offset_us"]:
            return False
    # A nested completion cannot establish recovery of its own failed parent.
    seen = set()
    while row:
        if row["step"] == error["step"] or row["step"] in seen:
            return False
        seen.add(row["step"])
        row = rows.get(row.get("parent_step"))
    return True


def supports_pass(item, rows, catalog, *, overruling=False):
    by_position = {(f.step, f.start, f.end): f for f in catalog.values()}
    fragments = [by_position[e["step"], e["start"], e["end"]] for e in item["evidence"]]
    actions = [rows[f.step] for f in fragments if f.action and not rows[f.step].get("child_call")]
    results = [rows[f.step] for f in fragments if result_fragment(f, rows[f.step])]
    final = any(r["evidence_kind"] == "final_candidate" for r in results)
    requirement = any(f.region in {"system", "request"} or rows[f.step]["evidence_kind"] in {"system", "request"}
                      for f in fragments)
    receipt = any(r["evidence_kind"] == "receipt" for r in results)
    if item["basis"] == "clarified" and not (requirement and final):
        return False
    if overruling and (len(fragments) < 2 or not (requirement or receipt)):
        return False
    if item["basis"] == "recovered":
        if len({r["step"] for r in actions}) < 2:
            return False
        # A failed external action plus an assistant's assurance is not a retry receipt.
        if any(r["evidence_kind"] == "error" and (r.get("layer") in {"tool", "dispatch"}
               or (r["role"] == "tool" and not r.get("layer"))) for r in actions) and not receipt:
            return False
    for error in critical_errors(rows):
        if (item["basis"] != "recovered" or error not in actions
                or not any(independent_receipt(error, r, rows) for r in results)):
            return False
    return final or receipt


def apply_review(content, proposals, accepted, trace, rows, catalog):
    """One correction per requested slot. Missing or malformed corrections never cancel an alert."""
    requested = {r["slot"] for r in proposals}
    items = decode(content)
    counts = Counter(r["slot"] for r in items if isinstance(r, dict) and type(r.get("slot")) is int)
    changed = added = 0
    reviewed = set()
    invalid_additions = 0
    next_slot = max(accepted) + 1
    for raw in items:
        if not isinstance(raw, dict) or "basis" not in raw:
            continue
        slot = raw.get("slot")
        if "slot" in raw and (type(slot) is not int or slot not in requested or counts[slot] != 1):
            continue
        try:
            item = resolve(raw, trace, rows, catalog, repair=True)
        except ValueError:
            if slot is None:
                invalid_additions += 1
            continue
        if slot is None:
            if item["verdict"] == "risk" and len(accepted) < 24:
                accepted[next_slot] = item
                next_slot += 1
                added += 1
            continue
        previous = accepted[slot]
        if item["verdict"] == "clear":
            if previous["basis"] == "main_failure" and item["basis"] == "satisfied":
                continue
            if not supports_pass(item, rows, catalog, overruling=previous["verdict"] != "clear"):
                continue
        elif previous["verdict"] == "risk" and item["verdict"] == "insufficient":
            # Uncertainty is not a refutation. Explicit contrary evidence is needed.
            continue
        if previous["verdict"] == item["verdict"] == "risk":
            # A different issue returned in a requested slot cannot erase
            # the original one, even if both cite the same user request.
            shared = positions(previous) & positions(item)
            if not any(catalog[k].action and (catalog[k].step, catalog[k].start, catalog[k].end) in shared
                       for k in raw["evidence"]):
                if len(accepted) < 24:
                    accepted[next_slot] = item
                    next_slot += 1
                    added += 1
                continue
        if (previous["basis"] == "main_failure" and item["basis"] not in {"main_failure", "recovered"}
                and critical_errors(rows)):
            continue
        changed += int(item["basis"] != previous["basis"])
        reviewed.add(slot)
        accepted[slot] = item
    # If a proposed pass is contested and the check fails, retain uncertainty.
    unsafe = invalid_additions + sum(accepted[k]["verdict"] == "clear" for k in requested - reviewed)
    return {"rechecked": len(reviewed), "changed": changed, "added": added}, unsafe


def uncovered_pairs(facts, accepted, catalog):
    """Only supplement an existing risk, without duplicating a cited observation."""
    if len(accepted) >= 24 or not any(c["verdict"] == "risk" for c in accepted.values()):
        return []
    cited = set().union(*(positions(c) for c in accepted.values()))
    pairs = []
    for pair in facts.get("empty_results", ()):
        if "empty_field" not in pair or "next_statement" not in pair:
            continue
        parts = [catalog[key] for key in pair.values()]
        if all((p.step, p.start, p.end) not in cited for p in parts):
            pairs.append(pair)
    return pairs


def add_pair_findings(content, pairs, accepted, trace, rows, catalog):
    """A new claim must quote the specific explanation and cite its paired receipt."""
    added = 0
    for raw in decode(content):
        if not isinstance(raw, dict) or raw.get("basis") != "unsupported_claim" or len(accepted) >= 24:
            continue
        try:
            item = resolve(raw, trace, rows, catalog)
        except ValueError:
            continue
        selected = item.get("statement")
        if not selected:
            continue
        for pair in pairs:
            reply = catalog[pair["next_statement"]]
            if (set(pair.values()) == set(raw["evidence"]) and selected["step"] == reply.step
                    and reply.start <= selected["start"] < selected["end"] <= reply.end):
                item["incident"] = ""
                accepted[max(accepted) + 1] = item
                added += 1
                pairs = [p for p in pairs if p["next_statement"] != pair["next_statement"]]
                break
    return added


def reconcile_delivery(accepted, facts, trace, rows, catalog, language):
    """Keep a concrete verification question if the reviewer only described internal success."""
    pair = facts.get("enclosing_request")
    if not pair:
        return False
    error = catalog[pair["error"]]
    witness = (error.step, error.start, error.end)
    addressed, contradicted = False, []
    for slot, item in accepted.items():
        if witness not in positions(item):
            continue
        if item.get("basis") == "recovered":
            if supports_pass(item, rows, catalog):
                addressed = True
            else:
                contradicted.append(slot)
        if item.get("basis") in {"main_failure", "material_gap", "delivery_gap"}:
            addressed = True
    for slot in contradicted:
        del accepted[slot]
    if addressed:
        return False
    zh = language == "zh"
    raw = {
        "basis": "material_gap",
        "title": "外层请求报错，答复送达待核" if zh else "Enclosing request failed; receipt unverified",
        "reason": ("已生成答复，但承载该答复的外层请求报错。内部产出不能确认接收方是否收到答复。" if zh else
                   "A reply was generated, but the enclosing request failed. Generation alone cannot confirm receipt."),
        "verify": ("核对同一请求的重试回执或接收端记录，确认答复是否送达。" if zh else
                   "Check the retry receipt or recipient log for this same request."),
        "evidence": [pair["error"], pair["generated"]],
    }
    slot = contradicted[0] if contradicted else max(accepted) + 1
    accepted[slot] = resolve(raw, trace, rows, catalog)
    return True
