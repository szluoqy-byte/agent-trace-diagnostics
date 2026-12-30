"""Offline correction of action ownership. No fitted parameters or extra model for selection."""

from collections import Counter
from dataclasses import asdict, dataclass
import re

from tracelens.diagnosis.modes import MODE_ENGINES
from . import causal_selection, event_explanation, event_review, event_selection, interventions


@dataclass(frozen=True)
class Policy:
    chain: bool = False
    offer: bool = False
    surface: bool = False
    applied: bool = False
    writes: str = ""
    first: str = ""
    majority: bool = False


VERSIONS = {
    51: Policy(),
    52: Policy(chain=True),
    53: Policy(offer=True),
    54: Policy(chain=True, offer=True),
    55: Policy(chain=True, offer=True, surface=True),
    56: Policy(chain=True, offer=True, surface=True, applied=True),
    57: Policy(chain=True, offer=True, surface=True, writes="ties"),
    58: Policy(chain=True, offer=True, surface=True, writes="distinct"),
    59: Policy(chain=True, offer=True, surface=True, writes="ties", first="both"),
    60: Policy(chain=True, offer=True, surface=True, writes="ties", first="dual"),
    61: Policy(chain=True, offer=True, surface=True, writes="ties", first="protected"),
    62: Policy(chain=True, offer=True, surface=True, writes="ties", first="evidence"),
    63: Policy(chain=True, offer=True, surface=True, writes="ties", first="evidence", majority=True),
}
_RESULT = re.compile(r"(?i)^(?:exit\s*code\s*[:=]\s*(\d{1,6})\b|(?:command|code) output\s*:|"
                     r"execution result\s*:|退出码\s*[:：]\s*(\d{1,6})\b|执行结果\s*[:：])")
_NEW_ACTION = re.compile(r"(?im)^\s*(?:\[(?:response|tool[ _]calls)\]|(?:next action|下一步操作)[:：])")
_PROGRAM = re.compile(r"(?im)^\s*\x60{3}(?:python|py|bash|sql|javascript|typescript|ruby|java|go|sh)\s*$|"
                      r"^\s*(?:import |from \S+ import |def |function |select .{1,200} from )")
_FAILED = re.compile(r"(?i)\b(?:traceback|execution failed|command failed)\b|执行失败")


def _frame(t, step):
    """An output followed by a new decision has a different owner."""
    action = event_review.action(t, step).strip()
    header = _RESULT.match(action)
    if not header or _NEW_ACTION.search(action) or _PROGRAM.search(action):
        return None
    status = header[1] or header[2]
    failed = bool(_FAILED.search(action[:450])) or status is not None and int(status) != 0
    return "failed" if failed else "returned"


def pairs(t):
    links = {}
    if t.outcome != "failed":
        return links
    for m in t.messages:
        if m.role != "assistant" or not m.step or t.messages[m.step - 1].role != "assistant":
            continue
        status = _frame(t, m.step)
        if not status:
            continue
        action = event_review.action(t, m.step - 1).strip()
        if _PROGRAM.search(action) or event_selection.is_call(action):
            links[m.step] = (m.step - 1, status)
    return links


def _same_operation(before, after):
    """A retry that only adds output does not create a new computation."""
    def operations(text):
        snippets = re.findall(r"(?ms)^\s*\x60{3}[^\n]*\n(.+?)^\s*\x60{3}", text)
        if len(snippets) != 1:
            return ()
        lines = [line.rstrip() for block in snippets for line in block.splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
        if lines:
            name = re.fullmatch(r"\s*print\(\s*([a-zA-Z_]\w*)\s*\)", lines[-1])
            if name:
                lines[-1] = name[1]
        return tuple(lines)
    a = operations(before)
    return bool(a and a == operations(after))


def producer(t, links, step, chain):
    if step not in links:
        return None
    action, state = links[step]
    if chain and state == "returned":
        # Trace consecutive outputs back to the calculation when an empty return was repeated.
        while action - 1 in links and links[action - 1][1] == "returned":
            prior = event_review.action(t, action - 1)
            payload = re.split(r"(?i)(?:code|command) output\s*:|执行结果\s*[:：]", prior)
            if len(payload) != 2 or payload[-1].strip():
                break
            previous = links[action - 1][0]
            if not _same_operation(event_review.action(t, previous), event_review.action(t, action)):
                break
            action = previous
    return action


def proposal(t, shared, step):
    if not event_selection.is_call(event_review.action(t, step)):
        return None
    high = {f.step for f in shared.checks if f.confidence == "high" and f.quote and f.support
            and f.quote in event_review.action(t, f.step) and type(f.basis) is int
            and f.basis != f.step and 0 <= f.basis < len(t.messages) and f.support in t.messages[f.basis].content}
    if step in high:
        return None
    replies = [s for s, _ in shared.anchors.replies if s < step]
    if not replies or replies[-1] not in high or len(high.intersection(replies)) != 1:
        return None
    return replies[-1]


def applied_action(t, shared, head, method):
    applied = causal_selection.confirmed(t, shared)
    coverage = causal_selection._submitted(t, applied)
    if head not in coverage or len(coverage) < 2 or max(coverage.values()) <= 0:
        return head
    if method == "distinct":
        terms = {s: set(causal_selection._WORD.findall(event_review.action(t, s).lower())) for s in coverage}
        required = set(causal_selection._WORD.findall(t.task_description.lower()))
        frequency = {w: sum(w in row for row in terms.values()) for w in required}
        coverage = {s: sum(1 / frequency[w] for w in sorted(values & required)) for s, values in terms.items()}
    if not max(coverage.values()):
        return head
    ties = [s for s, x in coverage.items() if x == max(coverage.values())]
    verified = {f.step for f in shared.checks if f.confidence == "high"}
    if head in verified:
        return head
    supported = [s for s in ties if s in verified]
    return min(supported or ties)


def adjust(t, shared, prior, links, rule):
    head = prior["step"]
    if not event_review.action(t, head) or t.outcome != "failed":
        return event_selection.Decision(None, "unavailable", ())
    step, route = head, prior["route"]
    if rule.writes and shared.changes:
        step = applied_action(t, shared, head, rule.writes)
        if step != head:
            route = "applied_evidence"
    elif head in links:
        step, route = producer(t, links, head, rule.chain), "producer"
    elif rule.offer and not shared.changes:
        source = proposal(t, shared, head)
        if source is not None:
            step, route = source, "checked_proposal"
    promoted = [step, head]
    if rule.surface:
        promoted += [i for i, status in links.values() if status == "failed"]
        promoted += [i for i, _ in links.values()]
    choices = dict.fromkeys([*promoted, *prior["candidates"]])
    return event_selection.Decision(step, route, tuple(choices)[:event_selection.MAX_CANDIDATES])


def combine(shared, picks, previous, mode, rule):
    pool = {picks[k].step for k in MODE_ENGINES[mode] if picks[k].step is not None}
    applied = {e.step for e in shared.changes}.intersection(pool)
    if len(pool) > 1 and (rule.first == "both" or rule.first == "dual" and mode == "standard"):
        return event_selection.Decision(min(applied or pool), "earlier", tuple(sorted(pool)))
    if len(pool) > 1 and mode == "standard" and rule.first in ("protected", "evidence"):
        eligible = applied or pool
        verified = {f.step for f in shared.checks if f.step in eligible}
        if verified and (not shared.anchors.replies or rule.first == "evidence"):
            eligible = verified
        return event_selection.Decision(min(eligible), "supported_earlier", tuple(sorted(pool)))
    if rule.majority and mode == "deep" and len(pool) > 1:
        count = Counter(picks[k].step for k in MODE_ENGINES[mode] if picks[k].step is not None)
        step, votes = count.most_common(1)[0]
        if votes >= 2:
            return event_selection.Decision(step, "majority", tuple(sorted(pool)))
    if rule.applied and len(pool) > 1 and not applied:
        moved = {picks[k].step for k in MODE_ENGINES[mode]
                 if picks[k].route in ("producer", "checked_proposal")}
        if len(moved) == 1:
            winner = next(iter(moved))
            return event_selection.Decision(winner, "owner", tuple(sorted(pool)))
    return causal_selection.combine(picks, mode, previous, shared)


async def evaluate(trace, settings, original, previous_modes, shared, complete, *, version):
    """Project an aligned R50 replay. Never request or reuse a justification for a different owner."""
    if trace.outcome != "failed":
        return {}
    from .intervention_policy import cited

    rule = VERSIONS[version]
    links = pairs(trace)
    picks, reasons, cache = {}, {}, {}
    members = MODE_ENGINES["deep"]
    for engine in members:
        before = original[engine]
        choice = adjust(trace, shared, before, links, rule)
        picks[engine] = choice
        s = choice.step
        if s is None:
            reasons[engine] = event_explanation.Reason(None)
        elif s == before["step"]:
            reasons[engine] = causal_selection._existing(trace, s, before)
        else:
            r = event_explanation.explain(trace, s, findings=shared.checks)
            if not r.cause:
                if s not in cache:
                    body = interventions.explanation_request(trace, settings, s)
                    cache[s] = await complete("explain", body) if body else None
                if cache[s]:
                    evidence = event_review.findings(trace, cache[s], focus=(s,))
                    r = event_explanation.explain(trace, s, findings=evidence)
                    if not r.cause:
                        r = cited(trace, s, cache[s])
            reasons[engine] = r
    confirmed = causal_selection.confirmed(trace, shared)
    for mode in ("standard", "deep"):
        earlier = previous_modes[mode]
        picks[mode] = combine(confirmed, picks, earlier.get("step"), mode, rule)
        s = picks[mode].step
        reasons[mode] = causal_selection.project(trace, mode, s, reasons, earlier)
    return {k: dict(**asdict(reasons[k]), route=v.route, candidates=v.candidates) for k, v in picks.items()}
