"""Validate findings independently. A repair may fill a rejected slot, never replace a valid one."""

import json
import re
from collections import Counter
from dataclasses import replace
from typing import Literal

from pydantic import Field, StrictInt, ValidationError, field_validator

from tracelens.contracts import Contract

from .evidence import citation, has_action
from .fragments import packet
from .layout import NON_ACTION_REGIONS


FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)
RISK_CATEGORIES = {"execution_failure", "business_risk", "delivery_gap"}
CATEGORIES = {"risk": RISK_CATEGORIES, "clear": {"verified"}, "insufficient": {"evidence_gap"}}


class Reference(Contract):
    step: StrictInt = Field(ge=0)
    quote: str = Field(min_length=1, max_length=600)


# Express each business decision once. Do not let the provider independently
# choose an incompatible verdict, category and reason for escalation.
BASES = {
    "main_failure": ("risk", "execution_failure", "execution"),
    "delivery_gap": ("risk", "delivery_gap", "delivery"),
    "constraint_violation": ("risk", "business_risk", "intent"),
    "unauthorized": ("risk", "business_risk", "authorization"),
    "unsupported_claim": ("risk", "business_risk", "grounding"),
    "material_gap": ("insufficient", "evidence_gap", "grounding"),
    "satisfied": ("clear", "verified", "delivery"),
    "clarified": ("clear", "verified", "intent"),
    "recovered": ("clear", "verified", "execution"),
}


class CommonFields(Contract):
    title: str = Field(min_length=1, max_length=180)
    reason: str = Field(min_length=1, max_length=1200)
    incident: str = Field(default="", max_length=48)
    slot: StrictInt | None = Field(default=None, ge=1, le=24)


class LegacyCheck(CommonFields):
    dimension: Literal["intent", "authorization", "execution", "delivery", "grounding"]
    verdict: Literal["risk", "clear", "insufficient"]
    category: str | None = None
    evidence: list[str | Reference] = Field(max_length=6)


class Finding(CommonFields):
    basis: str
    evidence: list[str] = Field(max_length=6)
    verify: str = Field(default="", max_length=400)
    statement: str = ""
    statement_part: str = ""

    @field_validator("statement", "statement_part", mode="before")
    @classmethod
    def optional_selection(cls, value):
        # An unusable text selection must not cost an otherwise valid finding.
        return value if isinstance(value, str) and len(value) <= 200 and len(value.strip()) >= 2 else ""


def decode(content):
    text = content.strip().removeprefix("\ufeff").strip()
    if fence := FENCE.fullmatch(text):
        text = fence[1]
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return []
    # Some JSON-mode providers emit the array itself or unwrap its sole
    # finding. Only the envelope is normalized. Item schema and proof checks
    # are unchanged, and extra fields on an envelope remain forbidden.
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and set(data) == {"checks"}:
        items = data["checks"]
    elif isinstance(data, dict) and "basis" in data and "checks" not in data:
        items = [data]
    else:
        return []
    return items if isinstance(items, list) and 1 <= len(items) <= 24 else []


def current_action(row, start, end):
    in_input = "input_start" in row and start < row["input_end"] and end > row["input_start"]
    in_context = any(region in NON_ACTION_REGIONS and start < right and end > left
                     for left, right, region in row.get("regions", ()))
    return has_action(row) and not in_input and not in_context


def reference(ref, trace, rows, catalog):
    if isinstance(ref, str):
        fragment = catalog.get(ref)
        if fragment is None:
            raise ValueError("unknown_fragment")
        return fragment.evidence(trace), fragment.action
    # Compatibility with a gateway returning the original step/quote schema.
    try:
        proof = citation(trace, rows, ref)
    except ValueError:
        raise ValueError("invalid_quote") from None
    current = current_action(rows[ref.step], proof["start"], proof["end"])
    if current:
        current = any(f.step == ref.step and f.action and f.start < proof["end"] and proof["start"] < f.end
                      for f in catalog.values())
    return proof, current


def result_fragment(frag, row):
    if not frag.action or row.get("child_call"):
        return False
    if row["evidence_kind"] == "receipt":
        if "output_end" in row:
            return frag.region == "output"
        return frag.region != "arguments"
    bounded = "output_start" in row or any(kind == "output" for _, _, kind in row.get("regions", ()))
    return row["evidence_kind"] == "final_candidate" and (not bounded or frag.region == "output")


def assistant_prose(frag, row, message):
    """Return the visible prose interval, never the parameters following a tool request."""
    if not frag.action or row.get("child_call") or row["role"] != "assistant":
        return None
    if row["evidence_kind"] not in {"final_candidate", "output", "action"}:
        return None
    if row["evidence_kind"] == "action" and "speech_end" not in row:
        return None
    if (message.evidence_fields or "input_start" in row or "output_start" in row) and frag.region != "output":
        return None
    end = min(frag.end, row.get("speech_end", frag.end))
    if frag.region not in {"output", "record"} or end <= frag.start:
        return None
    return replace(frag, end=end)


def requirement_fragment(frag, row):
    if frag.region in {"system", "request"}:
        return True
    if row.get("layer") == "policy" and frag.action:
        return True
    return (row["evidence_kind"] in {"request", "system"}
            and not any(kind in {"system", "request"} for _, _, kind in row.get("regions", ())))


def locate_statement(item, trace, prose):
    """Treat the model's selection only as a search key within cited assistant prose."""
    if not item.statement:
        return None
    located = None
    for key, frag in prose.items():
        if item.statement_part and item.statement_part != key:
            continue
        message = trace.messages[frag.step]
        offset = message.content.find(item.statement, frag.start, frag.end)
        if offset < 0:
            continue
        if located or message.content.rfind(item.statement, frag.start, frag.end) != offset:
            return None
        located = replace(frag, start=offset, end=offset + len(item.statement))
    return located.evidence(trace) if located else None


def resolve(raw, trace, rows, catalog, *, repair=False):
    try:
        schema = Finding if isinstance(raw, dict) and "basis" in raw else LegacyCheck
        item = schema.model_validate(raw)
    except ValidationError:
        raise ValueError("invalid_fields") from None
    if (not repair and item.slot is not None) or not item.title.strip() or not item.reason.strip():
        raise ValueError("invalid_fields")
    fields = item.model_dump(exclude={"slot", "evidence", "statement", "statement_part"})
    if isinstance(item, Finding):
        if item.basis not in BASES:
            raise ValueError("invalid_basis")
        verdict, category, dimension = BASES[item.basis]
        fields.update(verdict=verdict, category=category, dimension=dimension)
        if item.basis == "material_gap" and not item.verify.strip():
            raise ValueError("specify_what_to_verify")
        if verdict == "clear" or not item.verify.strip():
            fields.pop("verify")
    else:
        verdict, category = item.verdict, item.category
        if category is None and all(isinstance(r, Reference) for r in item.evidence):
            category = {"clear": "verified", "insufficient": "evidence_gap"}.get(
                verdict, {"execution": "execution_failure", "delivery": "delivery_gap"}.get(item.dimension, "business_risk"))
        if category not in CATEGORIES[verdict]:
            raise ValueError("invalid_category")
        fields["category"] = category
    proofs, action = [], False
    for ref in item.evidence:
        proof, current = reference(ref, trace, rows, catalog)
        if proof not in proofs:
            proofs.append(proof)
        action |= current
    if verdict != "insufficient" and not action:
        raise ValueError("missing_current_action")
    if isinstance(item, Finding):
        if item.basis in {"clarified", "unsupported_claim", "recovered"} and len(proofs) < 2:
            raise ValueError("cite_both_sides")
        if item.basis == "unsupported_claim":
            prose = {}
            for key in item.evidence:
                frag = catalog[key]
                if span := assistant_prose(frag, rows[frag.step], trace.messages[frag.step]):
                    prose[key] = span
            if not prose:
                raise ValueError("cite_assistant_statement")
            if selection := locate_statement(item, trace, prose):
                fields["statement"] = selection
        if item.basis in {"constraint_violation", "unauthorized"}:
            rules = {key for key, frag in catalog.items() if requirement_fragment(frag, rows[frag.step])}
            if rules and rules.isdisjoint(item.evidence):
                raise ValueError("cite_governing_rule")
        if verdict == "clear" and not any(
            result_fragment(catalog[key], rows[catalog[key].step]) for key in item.evidence
        ):
            raise ValueError("cite_current_result")
    return {**fields, "evidence": proofs}


def validate(content, trace, rows):
    """Strict, single-pass entry point for offline protocol checks."""
    items = decode(content)
    if not items:
        raise ValueError("invalid_envelope")
    _, catalog = packet(trace, {"messages": list(rows.values())})
    return [resolve(item, trace, rows, catalog) for item in items]


def assess(content, trace, rows, catalog, pending=None):
    items = decode(content)
    if pending is None:
        candidates = dict(enumerate(items, start=1))
    else:
        slots = [r["slot"] for r in items if isinstance(r, dict) and type(r.get("slot")) is int]
        counts = Counter(slots)
        candidates = {r["slot"]: r for r in items if isinstance(r, dict) and type(r.get("slot")) is int
                      and r["slot"] in pending and counts[r["slot"]] == 1}
    accepted, rejected = {}, {}
    for slot, raw in candidates.items():
        try:
            accepted[slot] = resolve(raw, trace, rows, catalog, repair=pending is not None)
        except ValueError as exc:
            issue = {"slot": slot, "error": str(exc)}
            if isinstance(raw, dict):
                for field in ("title", "basis", "dimension", "verdict"):
                    if isinstance(raw.get(field), str):
                        issue[field] = raw[field][:180]
            rejected[slot] = issue
    return accepted, rejected


def positions(item):
    return {(ref["step"], ref["start"], ref["end"]) for ref in item["evidence"]}


EMPTY_PAYLOAD = re.compile(r'<([\w.-]*(?:result|output|response))>\s*</\1>|'
                           r'(?<!\\)"(?:result|output|response)"\s*:\s*(?:null\b|""|\[\s*\]|\{\s*\})', re.I)


def same_failed_return(failure, claim, rows, shared):
    """One failure, an empty return and the assertion in the reply consuming it."""
    statement = claim.get("statement")
    if not statement:
        return False
    step = statement["step"]
    fields = [(left, right) for left, right, kind in rows[step].get("regions", ()) if kind == "tool_context"]
    if len(fields) != 1:
        return False
    left, right = fields[0]
    if not any(e["step"] == step and left <= e["start"] < e["end"] <= right
               and EMPTY_PAYLOAD.search(e["quote"]) for e in failure["evidence"]):
        return False
    witnesses = {p for p in positions(failure) | positions(claim) if current_action(rows[p[0]], *p[1:])
                 and rows[p[0]]["evidence_kind"] in {"action", "receipt", "error"}}
    if len(witnesses) != 1 or not witnesses <= shared:
        return False
    witness, = witnesses
    return rows[witness[0]]["evidence_kind"] == "error"


def shared_incident(a, b, rows):
    """Require a specific execution witness when independent drafts used different labels."""
    bases = {a.get("basis"), b.get("basis")}
    left, right = positions(a), positions(b)
    shared = {p for p in left & right if current_action(rows[p[0]], *p[1:])}
    if bases == {"unsupported_claim"} and a.get("statement") and a["statement"] == b.get("statement"):
        # A second draft may add the user's request to the same comparison.
        # Require the exact assertion and the same specific execution evidence.
        return (any(rows[p[0]]["evidence_kind"] in {"receipt", "error"} for p in shared)
                and all(rows[p[0]]["evidence_kind"] == "request" for p in left ^ right))
    if bases == {"main_failure"} and (left <= right or right <= left):
        errors = {p for p in left | right if rows[p[0]]["evidence_kind"] == "error"
                  and current_action(rows[p[0]], *p[1:])}
        return bool(errors) and errors <= shared
    if "unsupported_claim" in bases and bases & {"delivery_gap", "main_failure"}:
        failure, claim = (a, b) if b.get("basis") == "unsupported_claim" else (b, a)
        if same_failed_return(failure, claim, rows, shared):
            return True
        receipts = {p for p in left | right if rows[p[0]]["evidence_kind"] == "receipt"}
        return (len(receipts) == 1 and receipts <= shared and not any(
                    rows[p[0]]["evidence_kind"] == "error" for p in left | right)
                and any((e["step"], e["start"], e["end"]) in receipts and EMPTY_PAYLOAD.search(e["quote"])
                        for e in a["evidence"]))
    return False


def same_finding(a, b, rows):
    if a["verdict"] != b["verdict"]:
        return False
    if a.get("statement") and b.get("statement"):
        x, y = a["statement"], b["statement"]
        if x["step"] != y["step"] or x["end"] <= y["start"] or y["end"] <= x["start"]:
            return False
    left, right = positions(a), positions(b)
    if (left == right and a["title"] == b["title"] and a["reason"] == b["reason"]
            and a["dimension"] == b["dimension"] and a["category"] == b["category"]):
        return True
    if a["verdict"] != "risk":
        return False
    if shared_incident(a, b, rows):
        return True
    # A shared user request, final paragraph or reused label cannot collapse
    # independent failures of different actions or conclusions about different queries.
    anchors = [{p[0] for p in side if rows[p[0]]["evidence_kind"] in {"receipt", "error", "action"}
                and current_action(rows[p[0]], *p[1:])} for side in (left, right)]
    if all(anchors) and anchors[0].isdisjoint(anchors[1]):
        return False
    return (bool(a["incident"].strip()) and a["incident"] == b["incident"]
            and any(current_action(rows[step], start, end) for step, start, end in left & right))


def combine(accepted, rows):
    groups = []
    for slot in sorted(accepted):
        item = accepted[slot]
        for group in groups:
            if same_finding(group, item, rows):
                group["merged_count"] = group.get("merged_count", 1) + 1
                group["evidence"].extend(r for r in item["evidence"] if r not in group["evidence"])
                if "statement" in item and "statement" not in group:
                    group["statement"] = item["statement"]
                if item["reason"] not in group["reason"].split("\n"):
                    group["reason"] += "\n" + item["reason"]
                if item.get("verify") and item["verify"] not in group.get("verify", "").split("\n"):
                    group["verify"] = (group.get("verify", "") + "\n" + item["verify"]).strip()
                if item["category"] == "execution_failure":
                    if "basis" in item:
                        group["basis"] = item["basis"]
                    for key in ("title", "category", "dimension"):
                        group[key] = item[key]
                break
        else:
            groups.append(item)
    for item in groups:
        item.pop("incident")
    return groups
