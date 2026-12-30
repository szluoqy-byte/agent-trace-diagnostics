"""Dual-route shortlist. Only the offline comparison promotes an extra candidate."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from . import grounded
from .explanation import _native
from .modes import MODE_ENGINES

MAX_EXTRA = 2


@dataclass(frozen=True)
class Alternative:
    step: int
    reaches_both: bool
    consumed: bool
    direct_input: bool
    local_start: bool
    cited: bool
    detected: bool
    comparable_impact: bool
    multiple_targets: bool

    @property
    def promotion(self) -> str | None:
        # The impact list and an explicit reverse source edge provide different checks.
        if self.reaches_both and self.consumed and (self.local_start or (self.direct_input and self.cited)):
            return "shared_input"
        if self.multiple_targets and self.comparable_impact and (self.consumed or self.detected):
            return "propagation"
        return None

    @property
    def priority(self):
        return (bool(self.promotion), self.reaches_both, self.local_start and self.consumed,
                self.cited or self.detected, self.consumed, self.comparable_impact, -self.step)


@dataclass(frozen=True)
class Decision:
    pick: grounded.Pick
    incumbent: int | None
    heads: tuple[int, ...]
    alternatives: tuple[Alternative, ...] = ()


def _issues(trace, chief):
    candidates = (chief.get("official_output") or {}).get("candidates") or {}
    rows = candidates.get("candidate_error_steps") or []
    counts = Counter(row["step_id"] for row in rows if type(row.get("step_id")) is int)
    issues = {}
    for row in rows:
        step = row.get("step_id")
        if not grounded._eligible(trace, step) or counts[step] != 1:
            continue
        data = row.get("data_issue") or {}
        source = data.get("source_step")
        if (data.get("has_issue") is not True or not (data.get("explanation") or "").strip()
                or "source_step" not in data or source is not None and
                (type(source) is not int or not 0 <= source <= step)):
            continue
        issues[step] = row
    return issues


def _score(row):
    value = (row.get("impact") or {}).get("impact_score")
    return value if type(value) in (int, float) and 0 <= value <= 1 else None


def alternatives(trace, reports, heads, incumbent):
    """Collect display-only evidence upstream of the actual selected step."""
    issues = _issues(trace, reports["chief"])
    if incumbent not in issues:
        return ()
    anchor = _score(issues[incumbent])
    consumers = defaultdict(set)
    for step, row in issues.items():
        source = row["data_issue"]["source_step"]
        if source is not None and source < step:
            consumers[source].add(step)

    agent = reports["agentdebugx"]
    cited = {ref.get("step") for ref in agent.get("evidence") or []
             if _native(trace, incumbent, "agentdebugx", ref)}
    # Rule detections do not certify a fault. They can corroborate an already dominant issue.
    detected = {item["step_index"] for item in (agent.get("engine_detection") or {}).get("findings") or []
                if type(item.get("step_index")) is int and item.get("event_id") == f"step-{item['step_index']}"
                and (item.get("failure_mode") or {}).get("mode_id")}
    result = []
    for step, row in issues.items():
        if step >= min(heads):
            continue
        affected = (row.get("impact") or {}).get("affected_steps") or []
        targets = {s for s in affected if type(s) is int and step < s < len(trace.messages)
                   and trace.messages[s].content.strip()}
        linked = targets | consumers[step]
        if incumbent not in linked:
            continue
        score = _score(row)
        result.append(Alternative(
            step=step, reaches_both=set(heads) <= linked, consumed=bool(consumers[step]),
            direct_input=incumbent in consumers[step], local_start=row["data_issue"]["source_step"] in (None, step),
            cited=step in cited, detected=step in detected,
            comparable_impact=anchor is not None and score is not None and score >= anchor,
            multiple_targets=len(linked) > 1,
        ))
    return tuple(sorted(result, key=lambda entry: entry.priority, reverse=True)[:MAX_EXTRA])


def shortlist(trace, reports, *, mode):
    """Keep the original pick intact, even if a dependency ranks above both heads."""
    base = grounded.select(trace, reports, mode=mode)
    heads = tuple((reports[name].get("attribution") or {}).get("critical_step")
                  for name in MODE_ENGINES[mode] if name in reports)
    valid = tuple(s for s in heads if grounded._eligible(trace, s))
    unique = tuple(sorted(set(valid)))
    if mode != "standard" or len(valid) != 2 or base.step is None:
        return Decision(base, base.step, unique)
    extra = alternatives(trace, reports, unique, base.step)
    return Decision(base, base.step, unique, extra)


def select(trace, reports, *, mode):
    """Experimental automatic promotion, excluded from the workbench."""
    decision = shortlist(trace, reports, mode=mode)
    if decision.alternatives and (first := decision.alternatives[0]).promotion:
        return Decision(grounded.Pick(first.step, first.promotion), decision.incumbent,
                        decision.heads, decision.alternatives)
    return decision
