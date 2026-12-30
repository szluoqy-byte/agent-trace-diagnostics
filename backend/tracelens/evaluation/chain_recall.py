"""Offline retrieval of new owners and missing intermediate actions after the R61 projection."""

from dataclasses import asdict, dataclass, replace
import json
import re

from tracelens.diagnosis.modes import MODE_ENGINES
from . import action_owner, causal_chain as chain, causal_selection, event_explanation as explanation
from . import event_review as events, event_selection as selection, interventions


@dataclass(frozen=True)
class Run:
    first: int
    last: int
    length: int
    after: int


@dataclass(frozen=True)
class Path:
    actions: dict[int, chain.Action]
    assignments: tuple[tuple[int, int], ...]
    queries: tuple[int, ...]
    visits: tuple[int, ...]
    runs: tuple[Run, ...]
    programs: tuple[int, ...]
    replies: tuple[int, ...]
    transfers: tuple[int, ...]
    proposals: tuple[int, ...]
    failures: tuple[int, ...]
    empty: tuple[int, ...]


_QUERY = re.compile(r"(?i)(?:^|[_.-])(?:search|searched|query|typed|type|find)(?:[_.-]|$)")
_VISIT = re.compile(r"(?i)(?:^|[_.-])(?:visit|visited|clicked|click|open|opened|navigate|navigated)(?:[_.-]|$)")
_PAGING = re.compile(r"(?i)(?:^|[_.-])(?:scroll|scrolled|page|paginate|next)(?:[_.-]|$)")
_ROUTING = re.compile(r"(?i)^(?:next (?:speaker|agent)\b|下一(?:位|个)发言)")
_META = re.compile(r"(?i)^(?:updated (?:ledger|plan)|initial plan|(?:here is|here's) the updated|更新计划)")
_EMPTY = re.compile(r'(?i)(?:(?:code|command) output\s*:|执行结果\s*[:：])\s*(?:\[\s*\]|\{\s*\}|null|none)\s*$')
_VIEW = re.compile(r'''(?i)["']command["']\s*:\s*["'](?:view|read|list)["']''')


def _identity(item):
    """Ignore transport identifiers and rationale, preserve arguments that can change the operation."""
    text = item.text
    if text.startswith("["):
        try:
            envelope = json.loads(text)
            if isinstance(envelope, list) and len(envelope) == 1:
                method = envelope[0].get("function", {})
                args = method.get("arguments")
                if isinstance(args, str):
                    args = json.loads(args)
                if isinstance(args, dict):
                    relevant = {k: val for k, val in args.items() if k not in ("reasoning", "rationale")}
                    return item.operation, json.dumps(relevant, sort_keys=True, ensure_ascii=False)
        except (ValueError, AttributeError, RecursionError):
            pass
    return item.operation, text


def index(trace):
    items = {a.step: a for a in chain.actions(trace)}
    assignments, queries, visits, runs, programs, replies, transfers = [], [], [], [], [], [], []
    pending, key, repeat, executed = None, None, [], None
    proposals, failures, empty = [], [], []
    last_reply, confirmed = None, False
    for step, (producer, status) in action_owner.pairs(trace).items():
        if producer not in items or items[producer].kind != "program":
            continue
        if status == "failed":
            failures.append(producer)
        elif _EMPTY.search(events.action(trace, step)):
            empty.append(producer)
    for m in trace.messages:
        if m.role == "tool":
            # Retain explicit executions in the index, outside the assistant's
            # sequences of assignments, commands, retries and replies.
            continue
        if m.role == "user":
            pending, key, repeat, executed = None, None, [], None
            confirmed = last_reply is not None
        item = items.get(m.step)
        if not item or _ROUTING.match(item.text):
            continue
        if item.kind == "commit" and _VIEW.search(item.text.replace('\\"', '"')):
            item = items[m.step] = replace(item, kind="tool")
        if item.kind == "assign":
            pending = item.step
            continue
        if item.kind == "reply":
            if not _META.match(item.text):
                replies.append(item.step)
                pending, last_reply, confirmed = None, item.step, False
                if executed is not None:
                    transfers.append(item.step)
                    executed = None
            continue
        if item.kind == "commit" and confirmed:
            proposals.append(last_reply)
        last_reply, confirmed = None, False
        if pending is not None:
            assignments.append((pending, item.step))
            pending = None
        if item.kind == "program":
            programs.append(item.step)
        if _QUERY.search(item.operation):
            queries.append(item.step)
        if _VISIT.search(item.operation):
            visits.append(item.step)
        signature = _identity(item)
        if signature != key:
            if len(repeat) >= 3:
                runs.append(Run(repeat[0], repeat[-1], len(repeat), item.step))
            repeat = []
        key = signature
        repeat.append(item.step)
        executed = item.step
    return Path(items, tuple(assignments), tuple(queries), tuple(visits), tuple(runs),
                tuple(programs), tuple(replies), tuple(transfers), tuple(proposals),
                tuple(failures), tuple(empty))


def _valid(path, steps):
    return tuple(dict.fromkeys(s for s in steps if type(s) is int and s in path.actions
                               and not _ROUTING.match(path.actions[s].text)))


def _merge(*sources):
    # Interleave distinct evidence families before filling spare capacity.
    seen = set()
    distinct = [iter(seq) for seq in sources]
    while distinct:
        active = []
        for seq in distinct:
            for step in seq:
                if step not in seen:
                    seen.add(step)
                    active.append(seq)
                    yield step
                    break
        distinct = active


@dataclass(frozen=True)
class Evidence:
    head: int | None
    original: tuple[int, ...]
    local: tuple[int, ...]
    route: tuple[int, ...]
    model: tuple[int, ...]
    witnesses: tuple[int, ...]
    related: tuple[int, ...]


def collect(trace, engine, report, prior, start, shared, path, links):
    """Only this engine's candidate history and an independent reading of the trace."""
    head = start.get("step")
    if type(head) is not int or not events.action(trace, head):
        return Evidence(None, (), (), (), (), (), ())
    older = prior.get("candidates", ()) if report else ()
    stages = selection._local(trace, engine, report, {}) if report else ()
    local = _valid(path, [*older, *stages])
    brief = [u for u, _ in path.assignments]
    route = _valid(path, [
        *(run.last for run in path.runs), *path.visits[:1], *path.queries[:1], *brief[:1],
        *path.programs[:1], *path.transfers[:1], *shared.anchors.handoffs, *path.replies[-1:],
        *(r.first for r in path.runs), *(r.after for r in path.runs), *path.programs,
    ])
    direct = _valid(path, (f.step for f in links))
    witnesses = _valid(path, (f.basis for f in links))
    incoming = [s - 1 for s in direct if s - 1 in path.actions and path.actions[s - 1].kind == "assign"]
    decisions = [f.step for f in links if f.kind == "decision" and f.strong]
    related = _valid(path, [*reversed(path.proposals), *incoming, *decisions[:1],
                             *path.empty, *path.failures, *(f.step for f in shared.checks if f.confidence == "high")])
    return Evidence(head, tuple(start["candidates"]), local, route, direct, witnesses, related)


def retrieve(evidence, kind):
    x = evidence
    if x.head is None:
        return ()
    if kind == "restore":
        other = [*x.original, *x.local]
    elif kind == "structure":
        other = _merge(x.route, x.original, x.local)
    elif kind == "timeline":
        other = _merge(x.model, x.witnesses, x.original)
    elif kind == "balanced":
        other = _merge(x.route, x.model, x.witnesses, x.local, x.original)
    elif kind == "fill":
        other = [*x.original, *_merge(x.route, x.model, x.witnesses, x.local)]
    elif kind in ("reserve", "edges", "compact", "linked"):
        preserve = x.original if kind in ("compact", "linked") else x.original[:3]
        evidence = () if kind == "reserve" else x.related
        direct = [s for s in x.related if s + 1 in x.original and s + 1 in x.model] if kind == "linked" else []
        other = [*preserve, *direct, *_merge(evidence, x.route, x.model, x.witnesses, x.local, x.original)]
    else:
        raise ValueError("Unknown retrieval policy")
    return tuple(dict.fromkeys([x.head, *other]))[:selection.MAX_CANDIDATES]


@dataclass(frozen=True)
class Policy:
    retrieval: str
    review: str = "none"
    ownership: str = "keep"
    program: str = ""
    corroborate: bool = False
    direct_visit: bool = False


VERSIONS = {
    72: Policy("restore"),
    73: Policy("structure"),
    74: Policy("timeline", "long"),
    75: Policy("fill", "long"),
    76: Policy("balanced", "long"),
    77: Policy("structure", ownership="repeat"),
    78: Policy("balanced", "long", "loop"),
    79: Policy("balanced", "long", "model"),
    80: Policy("balanced", "long", "assign"),
    81: Policy("balanced", "long", "execute"),
    82: Policy("balanced", "long", "handoff"),
    83: Policy("balanced", "long", "upstream"),
    84: Policy("reserve", "long", "upstream"),
    85: Policy("edges", "long", "upstream"),
    86: Policy("compact", "long", "upstream"),
    87: Policy("edges", "navigation", "upstream"),
    88: Policy("edges", "navigation", "upstream", "first"),
    89: Policy("edges", "navigation", "upstream", "empty"),
    90: Policy("edges", "navigation", "upstream", "persistent"),
    91: Policy("edges", "long", "upstream", "persistent"),
    92: Policy("linked", "long", "upstream", "empty"),
    93: Policy("linked", "navigation", "upstream", "empty"),
    94: Policy("linked", "retry", "upstream", "supported"),
    95: Policy("linked", "long", "upstream", "unresolved"),
    96: Policy("linked", "navigation", "upstream", "unresolved"),
    97: Policy("linked", "long", "upstream", "repair"),
    98: Policy("linked", "long", "upstream", "repair", corroborate=True),
    99: Policy("linked", "delegated", "upstream", "repair", corroborate=True, direct_visit=True),
    100: Policy("linked", "focused", "upstream", "repair", corroborate=True, direct_visit=True),
    101: Policy("linked", "focused", "upstream", "repair", direct_visit=True),
    102: Policy("linked", "focused", "direct", "repair", corroborate=True, direct_visit=True),
    103: Policy("linked", "active", "direct", "repair", corroborate=True, direct_visit=True),
    104: Policy("linked", "active", "direct", "repair", direct_visit=True),
    105: Policy("linked", "active", "direct", "repair", corroborate=True, direct_visit=False),
    106: Policy("linked", "targeted", "direct", "repair", corroborate=True, direct_visit=True),
    107: Policy("linked", "single", "direct", "repair", corroborate=True, direct_visit=True),
}


def first_retry(path):
    return len(path.programs) >= 2 and path.programs[0] in path.failures + path.empty


def review_needed(trace, policy, path, shared):
    if trace.outcome != "failed":
        return False
    if policy.review == "retry" and first_retry(path) and not shared.changes and not shared.anchors.replies:
        return True
    if policy.review in ("delegated", "focused", "active", "targeted", "single"):
        if policy.review != "delegated" and shared.changes:
            return False
        if policy.review in ("active", "targeted", "single") and shared.anchors.replies:
            return False
        if policy.review == "single" and len(trace.messages) <= events.LONG:
            return bool(path.assignments and len(path.queries) == 1 and path.visits and
                        path.queries[0] < path.visits[0] and not path.programs)
        if (policy.direct_visit and path.queries and path.visits and path.assignments and not shared.changes
                and not shared.anchors.replies):
            return True
    if len(trace.messages) <= events.LONG:
        return False
    if policy.review == "navigation":
        return bool(path.queries and path.visits and not shared.changes and not shared.anchors.replies)
    return policy.review in ("long", "retry", "delegated", "focused", "active", "targeted", "single")


def _run_owner(path, head, links, *, require_link):
    for run in path.runs:
        if head < run.first:
            continue
        first = path.actions[run.first]
        if first.kind == "commit" or not _PAGING.search(first.operation):
            continue
        if not require_link or any(f.kind == "loop" and f.strong and
                                   (run.first <= f.step <= run.last or run.first <= f.basis <= run.last)
                                   for f in links):
            return run.last
    return None


def _entry_owner(path, head, links, mode):
    if not links or not links[0].strong:
        return None
    primary = links[0]
    if primary.step not in path.actions or primary.step >= head:
        return None
    assigned = dict(path.assignments).get(primary.step)
    if not path.visits or not path.queries or assigned is None:
        return None
    if primary.kind not in ("assignment", "acquisition"):
        return None
    if mode == "assign":
        return primary.step
    if assigned == primary.basis and assigned <= head:
        if mode == "execute" or primary.kind == "acquisition" or assigned in path.visits:
            return assigned
        return None
    if mode != "execute" and primary.basis not in path.actions:
        return primary.step
    return None


_ABANDONED = re.compile(r"(?i)\b(?:no (?:results?|data|tables?|rows?|records?|matches)|"
                        r"not (?:return|yield|find)|(?:got|returned) (?:nothing|empty)|"
                        r"could(?:n't| not) (?:find|locate|retrieve))\b|未找到|没有(?:结果|数据)|返回为空")
_EXECUTE = re.compile(r"(?i)\b(?:run|execute|test)\b|执行|运行")
_REPAIR = re.compile(r"(?i)\b(?:fix|correct|review|repair|revise|debug)\b|修复|检查|更正")
_PROBLEM = re.compile(r"(?i)\b(?:issue|bug|wrong|incorrect|failed|[a-z]*error)\b|报错|错误|异常|有问题")


def _repair_owner(path, head):
    """Require a task to run a program, explicit negative feedback, then another program."""
    for a, b in zip(path.programs, path.programs[1:]):
        if b > head:
            break
        first, feedback = path.actions.get(a + 1), path.actions.get(b - 1)
        if not first or not feedback or first.step >= feedback.step:
            continue
        if (first.kind == feedback.kind == "assign" and _EXECUTE.search(first.text)
                and _PROBLEM.search(feedback.text) and _REPAIR.search(feedback.text)):
            return a
    return None


def _view_target(item):
    if not item or item.kind != "tool" or not item.operation:
        return None
    try:
        payload = json.loads(_identity(item)[1])
    except (ValueError, RecursionError):
        return None
    if isinstance(payload, dict) and payload.get("command") in ("view", "read", "list"):
        target = payload.get("path")
        if isinstance(target, str) and target:
            return item.operation, target
    return None


def _corroborated_read(path, links, head):
    """A shared observation must coincide with a real inspection that was repeated at the same target."""
    for f in links:
        if not f.strong or f.kind != "acquisition" or not f.step < f.basis < head:
            continue
        first = _view_target(path.actions.get(f.basis))
        if first and any(g.strong and g.kind == "decision" and g.basis == f.basis
                         and g.step == f.basis + 1 and _view_target(path.actions.get(g.step)) == first
                         for g in links):
            return f.basis
    return None


def _retry_owner(path, links, head, policy):
    if policy == "repair":
        step = _repair_owner(path, head)
        if step is not None:
            return step
        policy = "unresolved"
    if not policy or not first_retry(path):
        return None
    a, b = path.programs[:2]
    if head < b:
        return None
    if policy == "first":
        return a
    if policy == "supported":
        if links and links[0].step == a and links[0].strong:
            return a
        return None
    if policy == "unresolved":
        # Require explicit acknowledgement of the missing input at the next attempt.
        # A non-empty replacement is insufficient to certify that the same input was recovered.
        text = path.actions[b].text.split("\x60\x60\x60", 1)[0]
        if a in path.empty and (b in path.empty or _ABANDONED.search(text[:600])):
            return a
        return None
    if a in path.empty or (policy == "persistent" and b in path.empty + path.failures):
        return a
    return None


def _owner(x, shared, path, links, policy, *, long):
    head, mode = x.head, policy.ownership
    if head is None or mode == "keep":
        return head, "kept"
    if mode == "model":
        if links and links[0].strong:
            return links[0].step, "timeline"
        return head, "kept"
    if shared.changes or shared.anchors.replies:
        return head, "protected"
    attempt = _retry_owner(path, links, head, policy.program)
    if attempt is not None:
        return attempt, "initial_attempt"
    if policy.corroborate:
        read = _corroborated_read(path, links, head)
        if read is not None:
            return read, "repeated_inspection"
    if policy.direct_visit and links and links[0].strong:
        f = links[0]
        if f.kind == "decision" and f.step in path.visits and f.basis in path.queries and f.basis < f.step:
            return f.step, "query_result"
    if mode == "direct" and not long:
        return head, "kept"
    end = _run_owner(path, head, links, require_link=mode != "repeat")
    if end is not None:
        return end, "abandoned_run"
    if mode not in ("repeat", "loop"):
        assigned = _entry_owner(path, head, links, mode)
        if assigned is not None:
            return assigned, "assignment_edge"
    if mode in ("upstream", "direct") and links and links[0].strong and links[0].kind == "acquisition":
        if path.visits and path.queries and path.queries[0] < path.visits[0] < links[0].step < head:
            return path.visits[0], "initial_source"
    return head, "kept"


def select(x, shared, path, links, policy, *, long):
    if x.head is None:
        return selection.Decision(None, "unavailable", ())
    step, route = _owner(x, shared, path, links, policy, long=long)
    if not long and policy.review in ("targeted", "single"):
        # Short timelines are only for checking a direct search-to-visit decision.
        # Keep the non-model alternatives, including programs and the original query.
        related = tuple(dict.fromkeys([*reversed(path.proposals), *path.empty, *path.failures,
                                       *(f.step for f in shared.checks if f.confidence == "high")]))
        x = replace(x, model=(), witnesses=(), related=_valid(path, related))
    pool = retrieve(x, policy.retrieval)
    ordered = tuple(dict.fromkeys([step, *pool]))[:selection.MAX_CANDIDATES]
    return selection.Decision(step, route, ordered)


def combine(trace, shared, choices, previous, mode):
    checked = causal_selection.confirmed(trace, shared)
    return action_owner.combine(checked, choices, previous, mode, action_owner.VERSIONS[61])


def _reason(trace, step, before, record, shared, links):
    if step is None:
        return explanation.Reason(None)
    if step == before.get("step"):
        return causal_selection._existing(trace, step, before)
    # Do not incorporate unrequested R28 views or another engine's findings.
    local = causal_selection.reason(trace, step, replace(record, recovery=causal_selection.Review()),
                                    shared, causal_selection.VERSIONS[50])
    if local.paired:
        return local
    for f in links:
        if f.step == step and f.strong:
            grounded = causal_selection._existing(trace, step, dict(
                step=step, cause=f.fault + " " + f.impact, source="timeline",
                quotes=[f.quote[:512]], basis=f.basis, support=f.support[:512]))
            if grounded.paired:
                return grounded
    return local


async def evaluate(trace, settings, start, records, prior, shared, complete, *, version):
    """Project one replay. One bounded timeline, then at most one missing explanation per changed step."""
    if trace.outcome != "failed":
        return {}
    from .intervention_policy import cited

    policy = VERSIONS[version]
    path = index(trace)
    links = ()
    if review_needed(trace, policy, path, shared):
        source = chain.packet(trace, settings, requested=True)
        if source:
            links = chain.read(trace, source, await complete("timeline", source.body))
    reasons, picks, extras = {}, {}, {}
    for engine in MODE_ENGINES["deep"]:
        before, rec = start[engine], records[engine]
        evidence = collect(trace, engine, rec.report, prior[engine], before, shared, path, links)
        choice = picks[engine] = select(evidence, shared, path, links, policy,
                                        long=len(trace.messages) > events.LONG)
        step = choice.step
        reason = _reason(trace, step, before, rec, shared, links)
        if step is not None and step != before.get("step") and not reason.cause:
            if step not in extras:
                body = interventions.explanation_request(trace, settings, step)
                extras[step] = await complete("explain", body) if body else None
            if extras[step]:
                findings = events.findings(trace, extras[step], focus=(step,))
                reason = explanation.explain(trace, step, findings=findings)
                if not reason.cause:
                    reason = cited(trace, step, extras[step])
        reasons[engine] = reason
    for mode in ("standard", "deep"):
        picks[mode] = combine(trace, shared, picks, prior[mode].get("step"), mode)
        step = picks[mode].step
        existing = start[mode] if step == start[mode].get("step") else prior[mode]
        reasons[mode] = (causal_selection.project(trace, mode, step, reasons, existing)
                         if step is not None else explanation.Reason(None))
    return {e: dict(**asdict(reasons[e]), route=v.route, candidates=v.candidates) for e, v in picks.items()}
