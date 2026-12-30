"""Independent offline step selectors. Never modify a stored diagnosis or its evidence."""

from dataclasses import dataclass
import re

from tracelens.diagnosis.evidence import root_evidence
from tracelens.diagnosis.input import eligible_step as eligible, require_linear_diagnosis
from tracelens.diagnosis.root_input import current_text, execution_error
from tracelens.trajectories.models import Trajectory

from . import step_review


@dataclass(frozen=True)
class Selection:
    step: int | None
    source: str


def agentdebugx(trace: Trajectory, report: dict) -> Selection:
    """Use the full-context reading only when both event identities are consistent."""
    if trace.outcome != "failed":
        return Selection(None, "not_failed")
    require_linear_diagnosis(trace)
    head = (report.get("attribution") or {}).get("critical_step")
    if eligible(trace, head) and execution_error(trace.messages[head]):
        # Do not count the preliminary reading twice (previous and auxiliary)
        # against a final adjudication citing the failed execution itself.
        body = current_text(trace.messages[head])
        if any(q.strip() and q in body for ref in root_evidence(report)
               if isinstance(q := ref.get("quote"), str)):
            return Selection(head, "cited_execution")
    for stage in (report.get("official_output") or {}).get("audit") or []:
        if stage.get("stage") != "global_read":
            continue
        candidate = stage.get("payload") or {}
        step = candidate.get("step_index")
        if eligible(trace, step) and candidate.get("event_id") == f"step-{step}":
            return Selection(step, "global_read")
    return Selection(head if eligible(trace, head) else None, "adjudication")


_CALL = re.compile(r"(?mi)^\[(tool[ _]calls?|function[ _]calls?)\]|^(调用以下工具|tool call|function call)[:：]")
_CALL_OBJECT = re.compile(r'^\s*\{[^{}]{0,80}"(?:tool_calls?|function_call)"\s*:')
_EDIT = re.compile(r'(?i)"(?:command|name)"\s*:\s*"(?:str_replace|edit|insert|overwrite|apply_patch|'
                   r'multi_edit|write_file|replace_in_file|edit_file|file_update|write)"')
_SCRIPT = re.compile(r"(?i)(?:\.write_text\(|\.write_bytes\(|\bwriteFileSync\(|\bsed\s+-\w*i|"
                     r"\bapply_patch\b|\.replace\(.{0,100}\).{0,70}\.write\()")
_PATH = re.compile(r'(?i)"(?:file_?path|path|filename|target_file)"\s*:\s*"([^"\n]+)"')
_AUXILIARY = re.compile(r"(?i)(?:^|[/_.-])(?:fixtures?|examples?|__?tests?__?|tests?|specs?|mock|debug|"
                        r"scratch|demo|repro(?:duce|duction)?)(?:$|[/_.-])")


def _is_call(text: str) -> bool:
    return bool(_CALL.search(text) or _CALL_OBJECT.search(text))


def _write_target(text: str) -> str | None:
    """None means no write. An empty target means a write to an unknown path."""
    if text.startswith("[observed "):
        text = re.split(r"(?m)^\[(?:response|tool calls)\]\s*", text)[-1]
    text = text.replace('\\"', '"')
    if not (_EDIT.search(text) or _SCRIPT.search(text)):
        return None
    path = _PATH.search(text)
    return path[1] if path else ""


@dataclass(frozen=True)
class Plan:
    head: int
    origin: int | None
    triggers: frozenset[int]
    writes: tuple[tuple[int, str], ...]
    replies: tuple[tuple[int, int], ...]
    preceding_reply: int | None

    def production_writes(self) -> list[tuple[int, str]]:
        return [(step, path) for step, path in self.writes if step <= self.head and not _AUXILIARY.search(path)]

    def views(self) -> tuple[str, ...]:
        if self.writes:
            return ("chain", "neutral") if len(self.production_writes()) > 1 else ()
        if self.preceding_reply is not None:
            return ("chain",)
        if self.replies or self.head == self.origin:
            return ()
        if self.head in self.triggers and (self.origin is None or self.origin >= self.head):
            return ("chain",)
        return ("chain", "neutral")


def plan(trace: Trajectory, upstream: dict) -> Plan | None:
    """Use only the unlocalized TrajDebug final output and visible execution events."""
    if trace.outcome != "failed":
        return None
    require_linear_diagnosis(trace)
    critical = upstream.get("critical_error") or {}
    head, origin = critical.get("unified_critical_step"), critical.get("agent_critical_step")
    if type(head) is not int or not 0 <= head < len(trace.messages):
        return None
    triggers = frozenset(x["step"] for x in upstream.get("step_triggers") or []
                         if x.get("attribution") == "agent" and type(x.get("step")) is int)
    writes, replies = [], []
    user_seen = False
    pending = 0
    for m in trace.messages:
        if m.role == "user":
            user_seen, pending = True, 0
        elif m.role == "tool":
            if user_seen:
                pending += 1
        elif eligible(trace, m.step):
            if _is_call(current_text(m)):
                target = _write_target(current_text(m))
                if target is not None:
                    writes.append((m.step, target))
            elif pending:
                replies.append((m.step, pending))
                pending = 0
    preceding_reply = None
    if (not writes and head >= 2 and head in triggers and _is_call(current_text(trace.messages[head]))
            and trace.messages[head - 1].role == "user" and head - 2 in dict(replies)):
        # A user turn alone is not proof of consent or of an earlier mistake.
        preceding_reply = head - 2
    return Plan(head, origin if eligible(trace, origin) else None, triggers, tuple(writes),
                tuple(replies), preceding_reply)


def _edit(p: Plan, chain: int | None, neutral: int | None) -> Selection:
    """Separate an actual edit from later reproduction and validation work."""
    changes = p.production_writes()
    # Consecutive revisions may supersede a defect. Moving past the last revision
    # to a prior edit of the same file needs two independently grounded proposals.
    if (len(changes) > 1 and changes[-1][0] < p.head and changes[0][1]
            and len({path for _, path in changes}) == 1):
        if chain == neutral and chain in dict(changes):
            return Selection(chain, "reviewed_edit")
        return Selection(changes[-1][0], "last_revision")
    supported = [step for step, _ in changes if step in (chain, neutral)]
    if supported:
        return Selection(min(supported), "reviewed_edit")
    if len(changes) == 1 and changes[0][0] != p.head:
        return Selection(changes[0][0], "only_edit")
    return Selection(p.head, "upstream")


def _reply(trace: Trajectory, p: Plan, chain: int | None) -> Selection:
    """A long tool sequence does not establish an error. Require an agent trigger at the reply."""
    if p.preceding_reply is not None and chain == p.preceding_reply:
        return Selection(chain, "reviewed_reply")
    if p.head in p.triggers and _is_call(trace.messages[p.head].content):
        return Selection(p.head, "triggered_call")
    step, count = max(p.replies, key=lambda entry: entry[1])
    if count >= 2 and step in p.triggers:
        return Selection(step, "triggered_reply")
    return Selection(p.head, "upstream")


def _dialogue(p: Plan, chain: int | None, neutral: int | None) -> Selection:
    head, origin = p.head, p.origin
    if head == origin:
        return Selection(head, "agreement")
    if origin is not None and origin < head and origin in (chain, neutral):
        return Selection(origin, "confirmed_origin")
    candidates = {head: "upstream"}
    if chain is not None and chain < head:
        candidates[chain] = "chain"
    if head not in p.triggers and neutral is not None and neutral < head:
        candidates.setdefault(neutral, "neutral")
        if chain is not None and chain < head and origin is not None and origin < head:
            candidates.setdefault(origin, "preceding_origin")
    step = min(candidates)
    return Selection(step, candidates[step])


def _proposal(trace, review):
    if not review or review.get("status") != "done":
        return None
    data = review.get("output")
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) and data[key].strip()
                                             for key in ("fault", "impact", "quote")):
        return None
    step, quote = data.get("step"), data["quote"]
    if eligible(trace, step) and len(quote.strip()) >= 4 and quote in current_text(trace.messages[step]):
        return step
    return None


def trajdebug(trace: Trajectory, upstream: dict, reviews: dict) -> Selection:
    """Check both the source event and the selected step. Do not reuse a displaced rationale."""
    p = plan(trace, upstream)
    if not p:
        return Selection(None, "unavailable")
    views = p.views()
    chain = _proposal(trace, reviews.get("chain")) if "chain" in views else None
    neutral = _proposal(trace, reviews.get("neutral")) if "neutral" in views else None
    if p.writes:
        result = _edit(p, chain, neutral)
    elif p.replies:
        result = _reply(trace, p, chain)
    else:
        result = _dialogue(p, chain, neutral)
    return result if eligible(trace, result.step) else Selection(None, "ineligible")


async def review_trajdebug(trace: Trajectory, upstream: dict, settings, *, complete=None):
    """Run only requested checks. A missing response leaves upstream evidence available."""
    from tracelens.diagnosis.arbitration import complete_once
    from tracelens.observability import log_scope

    p = plan(trace, upstream)
    results = {}
    for view in p.views() if p else ():
        body = step_review.request(trace, upstream, settings, view)
        if body:
            with log_scope(stage=f"step_review_{view}"):
                results[view] = await (complete or complete_once)(settings, body, step_review.parse)
    return trajdebug(trace, upstream, results), results


def selection_inputs(reports: dict, selections: dict[str, Selection]) -> dict:
    """Construct a transient input to upstream.shortlist, never a publishable diagnosis.

    The original step's summary and quotes cannot support a new step. TrajDebug's
    instance lifecycle is independent of its final pick and remains available.
    Missing engines stay missing. CHIEF is reused without modification.
    """
    inputs = dict(reports)
    for name in ("agentdebugx", "trajdebug"):
        if name not in reports:
            continue
        step = selections[name].step
        if (reports[name].get("attribution") or {}).get("critical_step") != step:
            inputs[name] = {"attribution": {"critical_step": step}}
            if name == "trajdebug":
                inputs[name]["instances"] = reports[name].get("instances") or []
    return inputs
