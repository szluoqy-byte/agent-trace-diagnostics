"""Require a grounded exception for each earlier candidate before moving the diagnosis."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EarlierStep(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    candidate_id: str = Field(min_length=1)
    kind: Literal["repaired", "unrelated", "independent"]
    reason: str = Field(min_length=1, max_length=400)
    repair_id: str | None = None
    proof_id: str | None = None


def check_exceptions(recommendation, candidates, evidence, assessments, cited):
    """Check the entire prefix as one decision. Partial proof cannot skip a candidate."""
    target = recommendation.step
    earlier = {r["critical_step"] for r in candidates.values()
               if r["critical_step"] is not None and r["critical_step"] < target}
    if not earlier or len(recommendation.exceptions) != len(earlier):
        return [], []
    high = {engine for engine, item in assessments.items() if item["support"] == "high"}
    if not any(ref["engine"] in high for ref in cited):
        return [], []
    if any(candidates[name]["critical_step"] in earlier for name in high):
        return [], []

    verified, sources = [], []
    for item in recommendation.exceptions:
        ref = evidence.get(item.candidate_id)
        if not (ref and ref.get("original_matched") and ref.get("role") == "candidate"
                and ref["step"] in earlier
                and candidates.get(ref["engine"], {}).get("critical_step") == ref["step"]):
            return [], []
        earlier.remove(ref["step"])
        entry = {"step": ref["step"], "kind": item.kind, "reason": item.reason}
        sources.append(ref)
        if item.kind == "repaired":
            repair = evidence.get(item.repair_id)
            if not (repair and repair.get("original_matched") and repair["step"] > ref["step"]):
                return [], []
            entry["repair_step"] = repair["step"]
            sources.append(repair)
        verified.append(entry)
    return sorted(verified, key=lambda item: item["step"]), sources


def chronological_step(chronology, target, steps):
    """Apply only server-verified decisions. A changed set of candidates invalidates the exception."""
    first = min(steps)
    skipped = [item["step"] for item in chronology["exceptions"]]
    if (skipped and type(target) is int and target in steps
            and skipped == sorted(step for step in steps if step < target)):
        return target
    return first
