"""Offline re-ranking of independently nominated and structurally verifiable action steps."""

from dataclasses import dataclass
from math import exp, log1p
import re

from tracelens.diagnosis import upstream

from . import event_review as events, event_selection as selection, interventions


def material_change(changes):
    """Prefer implementation over setup. Separate rewrites from local incremental corrections."""
    valid = [e for e in changes if not e.failed]
    if not valid:
        return None
    largest = max(x.size for x in valid)
    substantial = [x for x in valid if x.size * 2 >= largest]
    start = substantial[0]
    if len(substantial) > 1 and len({e.path for e in substantial}) == 1:
        rewrites = [e for e in substantial if e.replaces]
        # When each candidate is a separate attempt on the same target, keep its last revision.
        if rewrites:
            return rewrites[-1].step
        if all(b.step - a.step > 2 for a, b in zip(substantial, substantial[1:])):
            return substantial[-1].step
    return start.step


def transfer(trace, engine, prior, anchors, changes):
    """Structural baseline. Protect causal-chain evidence, real commits and competing summaries."""
    head = prior["step"]
    write = material_change(changes)
    if changes:
        return write if write is not None else head
    consumer = anchors.consumer
    if consumer is None or head == consumer or engine == "trajdebug":
        return head
    if type(head) is int:
        if selection.is_call(events.action(trace, head)) or dict(anchors.replies).get(head, 0) >= 2:
            return head
    return consumer


@dataclass(frozen=True)
class Common:
    anchors: selection.Landmarks
    changes: tuple[interventions.Edit, ...]
    checks: tuple[events.Finding, ...]
    scan: tuple[int, ...]
    audit: tuple[int, ...] = ()
    paired: tuple[events.Finding, ...] = ()


def observe(trace, scan, verified=(), contrasts=(), audit=None):
    """Shared evidence is derived exclusively from the input, never from an engine's diagnosis."""
    return Common(selection.landmarks(trace), interventions.edits(trace),
                  events.findings(trace, scan) + tuple(verified) + tuple(contrasts),
                  events.leads(trace, scan), events.leads(trace, audit), events.findings(trace, audit))

_SCRIPT = re.compile(r"(?im)^\s*```(?:python|py|bash|sql|sh|ruby|javascript|typescript|java|go)\s*$|"
                     r"^\s*(?:import [\w.]+|from \S+ import |def \w+\(|function \w+\(|SELECT \S+ FROM )")
_NAV = re.compile(r"(?i)^I (typed|clicked|visited|opened|scrolled|navigated|searched|went back)\b")
_EXECUTION = re.compile(r"(?im)^exitcode:\s*[1-9]|^traceback \(most recent|^.*(?:Error|Exception): ")
_INSTRUCTION = re.compile(r'(?i)^(please |请|[\s{]*"instruction_or_question"\s*:)')
_ANSWER = re.compile(r"(?i)^(?:#{1,3}\s*)?(?:final )?answer\b|^最终答复")
_COMMIT = re.compile(r"(?i)\b(?:confirm|proceed|authorize|shall I|would you like|approve)\b|是否|同意|确认")
_OUTCOME = re.compile(r"(?i)^exitcode:\s*\d+|^(?:code|command) output:|^execution result:")
_QUERY = re.compile(r"(?i)(?:\bsearch\w*\s*\(|\brequests\.get\s*\(|\burlopen\()")


def features(trace, engine, report, prior, common):
    """Sparse action features. No labels, task identifiers, answer keys, text vectors or peer outputs."""
    if trace.outcome != "failed" or not report:
        return {}
    raw = {m.step: a for m in trace.messages if (a := events.action(trace, m.step).strip())}
    if not raw:
        return {}
    first = prior["step"]
    anchors, edits = common.anchors, common.changes
    retained = {e.step: e for e in edits if not e.failed}
    best = material_change(edits)
    group = dict(anchors.replies) if not edits else {}
    max_run = max(group.values(), default=1)
    nav = {i: m[1].lower() for i, text in raw.items() if (m := _NAV.search(text))}
    click = [i for i, verb in nav.items() if verb in ("visited", "clicked", "opened")]
    scripts = [i for i, text in raw.items() if _SCRIPT.search(text) and not _OUTCOME.search(text)]
    checks = {f.step for f in common.checks}
    high = {f.step for f in common.checks if f.confidence == "high"}
    audit = {f.step for f in common.paired}
    local = list(selection._local(trace, engine, report, {}))
    issues = upstream._issues(trace, report) if engine == "chief" else {}
    sources = {row["data_issue"]["source_step"] for row in issues.values()}
    active = {row["step"] for row in (report.get("official_output") or {}).get("step_triggers") or []
              if row.get("attribution") == "agent" and type(row.get("step")) is int}
    result = {}
    failed = {e.step for e in edits if e.failed}
    nominated = set(local[1:])
    programs = set(scripts)
    first_nav = next(iter(nav), None)
    for i, text in raw.items():
        after = trace.messages[i + 1].content if i + 1 < len(trace.messages) else ""
        x = dict(
            previous=i == first,
            final_vote=i == local[0],
            alternative=i in nominated,
            trigger=i in active, source=i in sources,
            impact=upstream._score(issues.get(i, {})) or 0,
            scan=i in common.scan, supported=i in checks, strong=i in high,
            audit_primary=i in common.audit[:1], audit_support=i in audit,
            edit=i in retained, material=i == best, rejected=i in failed,
            reply=i in group, collected=group.get(i, 0) / max_run,
            consolidates=bool(group) and i == anchors.consumer,
            handoff=i in group and i in anchors.handoffs,
            proposes=i in group and bool(_COMMIT.search(text)),
            visited=i in nav, first_click=i in click[:1], first_query=i == first_nav,
            script=i in programs, first_script=i in scripts[:1],
            failed_run=i in programs and bool(_EXECUTION.search(after[:1400])),
            retrieve=i in programs and bool(_QUERY.search(text)),
            terminal=bool(_OUTCOME.match(text)), delegation=bool(_INSTRUCTION.search(text)),
            answer=bool(_ANSWER.search(text)), loop=i in anchors.loops, call=selection.is_call(text),
            progress=i / max(1, len(trace.messages) - 1),
            detail=min(1, log1p(len(text)) / 8),
        )
        result[i] = {name: float(v) for name, v in x.items() if v}
    return result


def score(weights, x):
    return sum(weights.get(k, 0.0) * v for k, v in x.items())


def fit(examples, *, penalty=4.0, iterations=60):
    """One conditional logit model per engine. A trajectory has unit weight regardless of its length."""
    if penalty <= 0:
        raise ValueError("Expected positive shrinkage")
    train = [(rows, gold) for rows, gold in examples if gold in rows and len(rows) > 1]
    if not train:
        raise ValueError("Missing training actions")
    weights = {}
    # Full-batch ascent with a conservative step, no random initialization or input-order ties.
    rate = 1 / (len(train) + penalty)
    for _ in range(iterations):
        delta = {k: -penalty * v for k, v in weights.items()}
        for rows, gold in train:
            logits = {i: score(weights, x) for i, x in rows.items()}
            peak = max(logits.values())
            masses = {i: exp(v - peak) for i, v in logits.items()}
            total = sum(masses.values())
            for i, x in rows.items():
                error = (i == gold) - masses[i] / total
                for k, v in x.items():
                    delta[k] = delta.get(k, 0.0) + v * error
        for k, v in delta.items():
            weights[k] = weights.get(k, 0.0) + v * rate
    return weights


def ordered(rows, weights, head):
    return sorted(rows, key=lambda s: (-score(weights, rows[s]), s != head, s))


_SEARCH = re.compile(r"(?i)\b(?:\w*search\w*|google|bing|urlopen)\s*\(")
_COMPUTE = re.compile(r"(?mi)^\s*(?:def \w+\(|class \w+|for .+ in .+:|"
                      r"\w+\s*=\s*(?:\w+[.[]|.+\s[-+*/]\s)|(?:from|import) (?:pandas|numpy|random|math)\b)")
_CONTROL = re.compile(r"(?i)\b(?:exception|access denied|permission denied|context length exceeded|"
                      r"no such file|invalid argument|unavailable|failed to start|timeout)\b|无法访问|权限不足")
_FINAL = re.compile(r"(?i)^#+\s*(?:verification|findings|answer|summary)\b|^final answer")
_ACT = re.compile(r"(?i)\b(?:create|delete|submit|cancel|reserve|send|pay|order|modify|update|book|"
                  r"approve|purchase|commit|transfer|issue|rename|remove|change|refund)(?:_|\b)")


def _indices(rows, name):
    return [i for i, x in rows.items() if x.get(name)]


def worth_reading(trace):
    """Request an independent reading only for multi-agent retrieval and navigation ambiguity."""
    texts = [events.action(trace, m.step).strip() for m in trace.messages]
    return (any(_NAV.search(x) for x in texts)
            or any(_SCRIPT.search(x) and _SEARCH.search(x) for x in texts)
            or any(_INSTRUCTION.search(x) for x in texts))


def _consumer(trace, common, rows, head):
    a = common.anchors
    if a.consumer is None:
        return head, "no_consolidation"
    text = events.action(trace, head)
    if head in rows and (
        dict(a.replies).get(head, 0) >= 2 or (head in a.handoffs and rows[head].get("supported"))
        or (selection.is_call(text) and _ACT.search(text[:200]))
    ):
        return head, "protected_decision"
    return a.consumer, "result_consumer"


def _browse(trace, rows, head, audit):
    nav = _indices(rows, "visited")
    if head is not None and (head in nav or _CONTROL.search(events.action(trace, head)[:480])):
        return head, "direct_navigation"
    for s in audit[:1]:
        if s in nav:
            return s, "reviewed_navigation"
    if head is not None and head in rows and rows[head].get("trigger") and head < nav[-1]:
        return head, "active_trigger"
    clicks = _indices(rows, "first_click")
    if clicks:
        return clicks[0], "source_choice"
    return head, "no_navigation_change"


def _program(trace, rows, head, audit):
    scripts = _indices(rows, "script")
    core = [i for i in scripts if _COMPUTE.search(events.action(trace, i)) and
            not _SEARCH.search(events.action(trace, i))]
    if head in rows and _FINAL.search(events.action(trace, head).strip()):
        return head, "checked_result"
    if core and (head is None or head in core or head not in scripts):
        return core[0], "first_implementation"
    for s in audit:
        if s in scripts and (rows[s].get("failed_run") or s in core):
            return s, "reviewed_execution"
    failed = _indices(rows, "failed_run")
    if failed and (head not in scripts or head == scripts[-1] and head not in failed):
        return failed[0], "failed_execution"
    if head in scripts:
        return head, "local_script"
    return None, "unresolved"


def route(trace, engine, common, rows, head, ranking):
    if not rows:
        return None, "unavailable"
    if common.changes:
        write = material_change(common.changes)
        return (write, "material_change") if write is not None else (head, "rejected_changes")
    if common.anchors.replies:
        if engine == "trajdebug" and head in rows:
            return head, "causal_chain"
        return _consumer(trace, common, rows, head)
    if _indices(rows, "visited"):
        if _indices(rows, "delegation") and any(
            rows[i].get("delegation") for i in _indices(rows, "script")
        ):
            return next(i for i in _indices(rows, "script") if rows[i].get("delegation")), "delegated_script"
        return _browse(trace, rows, head, common.audit)
    if _indices(rows, "script"):
        s, why = _program(trace, rows, head, common.audit)
        if s is not None:
            return s, why
    return ranking[0], "ranked"


_DERIVED = re.compile(r"(?i)^(?:(?:[#*]+\s*)?(?:findings|verification|summary|answer|conclusion)\b|"
                      r"based on|according to|given (?:the|these)|(?:the |these ).{0,30}(?:confirm|indicate|"
                      r"suggest|show|demonstrate|successfully|provide)|根据|据此|综上)")
_EXTRACT = re.compile(r"(?i)\b(?:scrape\w*|parse\w*|read_\w+|extract\w*|load_\w+)\(")
_REPAIR = re.compile(r"(?i)\b(?:no (?:tables?|data|results?)|did not|does not|didn't|unable|failed|"
                     r"unexpected|missing|error|misunderstanding|incorrect|not as expected|wasn't|cannot|"
                     r"could not|issue|not found)\b|无法|错误|未能")
_ASSERT = re.compile(r"(?i)^(?:\*+|#+\s*)?(?:verification|findings|answer|conclusion|final answer)\b")


def lineage(trace, engine, common, rows, head, ranking):
    """Conserve a supported decision when an earlier attempt was corrected or merely exploratory."""
    selected, why = route(trace, engine, common, rows, head, ranking)
    if not rows or common.changes:
        return selected, why
    if common.anchors.replies:
        if head is None or engine == "trajdebug":
            return selected, why
        step = common.anchors.consumer
        if step is not None and selected == head and step != head:
            pending = dict(common.anchors.replies)
            if (step < head and pending[step] > pending.get(head, 0)
                    and not rows[head].get("supported") and head in pending):
                return step, "unverified_summary"
        return selected, why
    text = events.action(trace, head).strip()
    if _indices(rows, "visited"):
        if why == "delegated_script":
            return selected, why
        if head is not None and head < (_indices(rows, "first_click") or [-1])[0] and (
                rows.get(head, {}).get("trigger") or rows.get(head, {}).get("supported")):
            return head, "prior_control"
        if head is not None and why != "direct_navigation" and common.audit:
            lead = common.audit[0]
            upstream = [s for s in _indices(rows, "visited") if s + 1 == lead]
            if upstream and lead < head and not _CONTROL.search(text[:400]):
                return upstream[0], "navigation_before_review"
        return selected, why
    scripts = _indices(rows, "script")
    if not scripts:
        return selected, why
    if _ASSERT.search(text):
        return head, "explicit_conclusion"
    first = scripts[0]
    if head is not None and head < first and len(text.split()) == 1 and text in {
            m.name for m in trace.messages if m.name}:
        return head, "assignment"
    # A subsequent implementation may use the artifact successfully delivered by the first.
    if head in scripts and first < head and _DERIVED.match(text) and not _REPAIR.search(text[:180]):
        return head, "downstream_computation"
    if (head not in scripts and head is not None and head > scripts[-1]
            and _DERIVED.match(text) and not rows[head].get("terminal")):
        return head, "downstream_judgement"
    if head is not None and head in rows and rows[head].get("terminal"):
        before = [s for s in scripts if s < head]
        if before:
            return before[-1], "author_before_output"
    if len(scripts) > 1:
        next_text = events.action(trace, scripts[1]).strip()
        if _REPAIR.search(next_text[:220]) and (
            rows[first].get("failed_run") or _EXTRACT.search(events.action(trace, first))
        ):
            return first, "first_data_error"
    if selected not in scripts and head is not None and head not in scripts and why == "ranked":
        return head, "retain_analysis"
    return selected, why


def selective(trace, engine, common, rows, head, ranking):
    """Protect evidence of an independent later failure or a validated result. Avoid voting on length."""
    chosen, route_name = lineage(trace, engine, common, rows, head, ranking)
    if not rows or common.changes or common.anchors.replies:
        return chosen, route_name
    if _indices(rows, "visited"):
        if (head in rows and not rows[head].get("visited") and common.audit
                and rows.get(common.audit[0], {}).get("visited") and common.audit[0] < head):
            return common.audit[0], "attested_navigation"
        return chosen, route_name
    scripts = _indices(rows, "script")
    if head is None or not scripts or head not in rows:
        return chosen, route_name
    first = scripts[0]
    text = events.action(trace, head).strip()
    # A fresh failing command is more than a symptom of an earlier failed attempt.
    if rows[head].get("failed_run"):
        return head, "fresh_failure"
    if (head in scripts and head > first and _DERIVED.match(text)
            and _OUTCOME.match(events.action(trace, first + 1).strip())
            and not rows[first].get("failed_run") and not _EXTRACT.search(events.action(trace, first))):
        return head, "used_result"
    if head > first and (rows[head].get("terminal") or re.search(r"\b\w+(?:Error|Exception)\b", text[:180])):
        if _COMPUTE.search(events.action(trace, first)) and not _SEARCH.search(events.action(trace, first)):
            return first, "producer"
    if head > first and head not in scripts:
        if (_DERIVED.match(text) and not rows[head].get("terminal") and not _REPAIR.search(text[:180])
                and not rows[first].get("failed_run")):
            return head, "consumed_output"
        failures = _indices(rows, "failed_run")
        if failures and not _ASSERT.match(text) and not (
                head > scripts[-1] and not rows[scripts[-1]].get("failed_run")
                and _SEARCH.search(events.action(trace, scripts[-1]))
        ):
            return failures[0], "failed_producer"
        if chosen in scripts and _SEARCH.search(events.action(trace, chosen)) and not rows[chosen].get("failed_run"):
            return head, "exploratory_query"
    if head not in scripts and head > first and _REPAIR.search(text[:180]):
        program = events.action(trace, first)
        if _COMPUTE.search(program) and not _SEARCH.search(program):
            return first, "reworked_program"
    return chosen, route_name


def _transaction(trace, head, rows, common):
    """Distinguish information retrieval, an offer, a follow-up and an independent mutation."""
    text = events.action(trace, head)
    if not selection.is_call(text):
        return None
    method = re.search(r'(?im)^\s*-\s*([\w.-]+)\s*\(|"name"\s*:\s*"([^"]+)"', text)
    if not method:
        return None
    name = method[1] or method[2]
    a = common.anchors
    if re.match(r"(?i)^(?:find|get|list|show|describe|read|query|search|look_?up)(?:_|[.])", name):
        if a.consumer is not None and head < a.consumer:
            return a.consumer, "lookup_consumer"
        return None
    if not _ACT.match(name) or rows[head].get("supported"):
        return None
    earlier = [s for s, _ in a.replies if s < head and rows[s].get("proposes")]
    if not earlier:
        return None
    last = earlier[-1]
    if (last == head - 2 and trace.messages[head - 1].role == "user"
            and not rows[last].get("supported")):
        # A lone affirmative response does not prove that the offer was defective.
        return None
    if last == a.consumer or rows[last].get("supported") or a.consumer is not None and head < a.consumer:
        return last, "offer_before_commit"
    return None


def path(trace, engine, common, rows, head, ranking):
    choice = selective(trace, engine, common, rows, head, ranking)
    if not rows or common.changes:
        return choice
    if common.anchors.replies:
        if head in rows and engine != "trajdebug":
            return _transaction(trace, head, rows, common) or choice
        return choice
    if _indices(rows, "visited") and common.audit:
        s = common.audit[0]
        if rows.get(s, {}).get("visited") and head is not None and s < head:
            return s, "reviewed_navigation"
    return choice
