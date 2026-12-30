"""Offline causal candidates. Collect per-engine leads separately from the shared raw evidence."""

from dataclasses import dataclass
import re

from tracelens.diagnosis.input import require_linear_diagnosis
from tracelens.diagnosis import upstream

from . import event_review as review, step_selection as r7

MAX_CANDIDATES = 6
_PATH = re.compile(r"""(?:["'](?:path|file_path|filename)["']\s*:\s*["']|"""
                   r"""open\(["']|(?:>>?|writeFileSync\()\s*["']?)([^"'\s<>]+)""")
_TEMP = re.compile(r"(?i)(?:^|/)(?:tmp/|(?:tests?|spec|scratch|debug|repro(?:duce)?|demo|mock)[_.-])")
_SHELL = re.compile(r"""(?i)(?:\bsed\s+-\w*i\b|\bcat\b[^\n]*?(?<!<)>(?!>)|\bopen\(.{1,180}?,\s*['"]w|"""
                    r"\bwriteFileSync\(|\bwrite_(?:text|bytes)\(|\bapply_patch\b)")
_CALL = re.compile(r'(?i)^\s*\[\s*\{.{0,80}?"(?:function|type|index|id)"\s*:')


@dataclass(frozen=True)
class Landmarks:
    edits: tuple[int, ...]
    replies: tuple[tuple[int, int], ...]
    loops: tuple[int, ...]
    handoffs: tuple[int, ...]
    entry: tuple[int, ...]

    @property
    def consumer(self):
        # A material consolidation point is a candidate, never proof of a fault.
        step, count = max(self.replies, key=lambda row: row[1], default=(None, 0))
        return step if count >= 2 else None

    @property
    def leads(self):
        edits = self.edits
        if edits:
            return (*edits[:2], *edits[-1:], *self.handoffs[:1])
        return (self.consumer, *self.handoffs[:1], *self.entry[:2], *self.loops[:1])


def is_call(text):
    return r7._is_call(text) or bool(_CALL.search(text))


def _production(text):
    text = text.replace('\\"', '"').replace("\\n", "\n")
    if r7._write_target(text) is None and not _SHELL.search(text):
        return False
    paths = _PATH.findall(text)
    target = r7._PATH.search(text)
    path = target[1] if target else next(iter(paths), "")
    return not (r7._AUXILIARY.search(path) or _TEMP.search(path))


def landmarks(trace) -> Landmarks:
    require_linear_diagnosis(trace)
    edits, replies, loops, handoffs, entry = [], [], [], [], []
    pending, previous, count, first = 0, "", 0, None
    user = False
    for m in trace.messages:
        if m.role == "user":
            user, pending = True, 0
            previous, count = "", 0
        if m.role == "tool":
            if user:
                pending += 1
            continue
        text = review.action(trace, m.step).strip()
        if not text:
            continue
        if _production(text):
            edits.append(m.step)
        if len(entry) < 2 and (is_call(text) or re.match(
            r"(?i)^(?:please\s+|请|I (?:typed|clicked|searched|visited)\b)", text
        )):
            entry.append(m.step)
        if pending and not is_call(text):
            replies.append((m.step, pending))
            pending = 0
        if is_call(text) and m.step >= 2 and trace.messages[m.step - 1].role == "user":
            if replies and replies[-1][0] == m.step - 2:
                handoffs.append(m.step - 2)
        # Ignore changing observations, but retain the query or command itself.
        key = re.sub(r'(?i)"id"\s*:\s*"[^"]+"', "", text)[:240].strip()
        if not is_call(text) and len(text.splitlines()[0]) >= 12:
            key = text.splitlines()[0][:240]
        if key == previous:
            count += 1
            if count == 3:
                loops.append(first)
        else:
            previous, count, first = key, 1, m.step
    return Landmarks(tuple(edits), tuple(replies), tuple(loops), tuple(handoffs), tuple(entry))


def _local(trace, engine, report, reviews):
    raw = report.get("official_output") or {}
    yield (report.get("attribution") or {}).get("critical_step")
    if engine == "trajdebug":
        for view in ("chain", "neutral"):
            yield r7._proposal(trace, reviews.get(view))
        for item in raw.get("full_instance_states") or []:
            if (not item.get("parse_failed") and not item.get("exploration_suppressed")
                    and item.get("fix_status") == "active" and item.get("attribution") == "agent"):
                step = item.get("qualified_origin_step")
                yield item.get("origin_step") if step is None else step
        for item in raw.get("step_triggers") or []:
            if item.get("attribution") == "agent":
                yield item.get("step")
    elif engine == "agentdebugx":
        for stage in raw.get("audit") or []:
            if stage.get("stage") == "structure_probe":
                probe = (stage.get("payload") or {}).get("candidate") or {}
                step = probe.get("step_index")
                if probe.get("event_id") == f"step-{step}":
                    yield step
    elif engine == "chief":
        issues = upstream._issues(trace, report)
        yield from sorted(issues, key=lambda i: -(upstream._score(issues[i]) or 0))
    else:
        raise ValueError("Unknown engine")


def pool(trace, engine, report, head, reviews, scan, anchors, contrasts=(), *, leads_only=()):
    """The same cap applies even to long inputs. A failed engine cannot inherit another output."""
    if not report or trace.outcome != "failed":
        return ()
    local = list(_local(trace, engine, report, reviews))
    leads = [i for i in anchors.leads if i is not None]
    new = [f.step for f in scan]
    compared = [c.finding.step for c in contrasts]
    if anchors.edits:
        substantial = sorted(anchors.edits, key=lambda s: -len(review.action(trace, s)))
        order = [head, *compared[:1], *leads[:2], anchors.edits[-1], *substantial, *new, *local]
    else:
        order = [head, *new[:1], *leads[:2], *new[1:2], *compared[:1], *local[:2],
                 *leads[2:], *new[2:], *local[2:]]
    # A one-sided citation can occupy spare capacity, never produce a verdict.
    order.extend(leads_only)
    return tuple(dict.fromkeys(i for i in order if review.action(trace, i).strip()))[:MAX_CANDIDATES]


@dataclass(frozen=True)
class Decision:
    step: int | None
    route: str
    candidates: tuple[int, ...]


def _shared_targets(anchors):
    if anchors.edits:
        return tuple(dict.fromkeys((*anchors.edits[:2], *anchors.edits[-1:])))
    if anchors.consumer is not None:
        return tuple(dict.fromkeys((anchors.consumer, *anchors.handoffs[-1:])))
    return ()


def verification(trace, anchors, scan):
    """No engine output in this shared check. Only re-open an uncovered high-risk interaction."""
    targets = _shared_targets(anchors)
    if not targets or any(f.step == targets[0] for f in scan):
        return ()
    return tuple(i for i in targets if i not in {f.step for f in scan})


def _linked(trace, step, head, anchors):
    if step is None or head is None or step >= head:
        return False
    if anchors.edits:
        return step in anchors.edits and head not in anchors.edits
    return step in dict(anchors.replies) and (
        step in anchors.handoffs or is_call(review.action(trace, head))
        or dict(anchors.replies).get(head) == 1
    )


def relayed(trace, source, head):
    """A verbatim instruction forwarded without change may already embody the decision."""
    if source >= head:
        return False
    message = review.action(trace, head).strip()
    return len(message) >= 40 and message in review.action(trace, source)


def choose(trace, engine, report, head, reviews, anchors, scan, verified=(), contrasts=(), *, leads_only=()):
    """Review the local incumbent against independently attested actions, not a positional vote."""
    candidates = pool(trace, engine, report, head, reviews, scan, anchors, contrasts, leads_only=leads_only)
    if not candidates:
        return Decision(None, "unavailable", ())
    own = {s for s in _local(trace, engine, report, reviews) if r7.eligible(trace, s)}
    if type(head) is not int or head not in candidates:
        return Decision(None, "no_action", candidates)
    decision = Decision(head, "incumbent", candidates)
    # A current decision independently flagged at the point that consumed the
    # evidence must not be displaced by a finding from a different user turn.
    if not anchors.edits and head == anchors.consumer:
        return decision
    # The global read may be the only vote for a different mechanism. Only
    # displace it on a demonstrable hand-off, not merely a nearby side effect.
    if engine == "agentdebugx" and (anchors.edits or anchors.consumer is None):
        return decision
    for c in contrasts:
        f = c.finding
        if f.step not in candidates or head == f.step:
            continue
        if f.confidence == "high" and head in dict(c.exclusions):
            return Decision(f.step, "excluded_alternative", candidates)
        if (f.confidence == "high" and any(item.step == f.step for item in scan)
                and relayed(trace, f.step, head)):
            return Decision(f.step, "forwarded_decision", candidates)
        if (f.step in anchors.edits and f.basis > f.step and trace.messages[f.basis].role == "tool"
                and not any(x.step == head for x in (*verified, *scan))):
            # A later concrete edit can introduce an independent defect. Both
            # ends need evidence. Protect an already corroborated edit.
            if (engine == "trajdebug" and head in anchors.edits
                    and any(r7._proposal(trace, v) == head for v in reviews.values())):
                continue
            return Decision(f.step, "edit_with_result", candidates)
    # A later edit is not automatically a fix. A verified, original mutation
    # with an observable consequence before a later revision deserves review.
    for f in verified:
        if (f.step in candidates and f.step in anchors.edits and head in anchors.edits
                and f.step < f.basis < head and f.kind == "execution" and f.confidence == "high"
                and not any(x.step == head for x in (*verified, *scan))):
            return Decision(f.step, "surviving_change", candidates)
    # A direct fault at a hand-off or actual write can precede a symptom.
    for f in (*scan, *verified):
        if f.step not in candidates or f.confidence != "high":
            continue
        if engine == "agentdebugx" and (
            f.step != anchors.consumer or f not in verified
            or any(x.step == head for x in (*scan, *verified))
            or (f.step not in own and f.basis < f.step and not is_call(review.action(trace, head)))
        ):
            continue
        if f.step == head:
            if f.kind == "decision" or head in anchors.edits:
                return decision
            continue
        if (f.kind == "decision" and f.step == anchors.consumer and not anchors.edits
                and f.step < head and head in dict(anchors.replies)
                and dict(anchors.replies)[f.step] > dict(anchors.replies)[head]):
            return Decision(f.step, "decision_before_summary", candidates)
        if _linked(trace, f.step, head, anchors) and (f.step in own or f.step in _shared_targets(anchors)):
            return Decision(f.step, "attested_source", candidates)
    return decision


def combine(trace, reports, decisions, anchors, scan, *, mode):
    """Choose only within this mode. A nomination shared via the raw scan counts once."""
    if mode not in ("standard", "deep"):
        raise ValueError("Expected standard or deep")
    names = ("agentdebugx", "chief") + (("trajdebug",) if mode == "deep" else ())
    scoped = {}
    for name in names:
        if name not in reports:
            continue
        original, step = reports[name], decisions[name].step
        if (original.get("attribution") or {}).get("critical_step") == step:
            scoped[name] = original
        else:
            scoped[name] = {"attribution": {"critical_step": step}}
            if name == "trajdebug":
                scoped[name]["instances"] = original.get("instances") or []
    selected = upstream.shortlist(trace, scoped, mode=mode).pick.step
    heads = [decisions[name].step for name in scoped if decisions[name].step is not None]
    choices = tuple(dict.fromkeys(heads))
    if len(choices) <= 1:
        return Decision(next(iter(choices), None), "only_choice", choices)
    edits = [s for s in choices if s in anchors.edits]
    if len(edits) == 1 and (
        all(s in anchors.edits or s not in dict(anchors.replies) for s in choices)
        or any(f.step == edits[0] and f.kind == "execution" for f in scan)
    ):
        return Decision(edits[0], "sole_mutation", choices)
    # Agreement downstream can reflect a shared symptom. Require a specific
    # actionable role or an independent check, keeping the incumbent otherwise.
    chain = decisions.get("trajdebug") if "trajdebug" in scoped else None
    if chain and chain.step is not None and heads.count(chain.step) > 1:
        return Decision(chain.step, "confirmed_chain", choices)
    if chain and chain.step is not None and (
        chain.step in anchors.edits or chain.step in dict(anchors.replies)
    ) and chain.step == selected:
        return Decision(selected, "retained_source", choices)
    for f in scan:
        if f.step in choices and f.confidence == "high" and (
            f.kind == "decision" or f.step in anchors.edits or f.step in anchors.handoffs
            or (f.kind == "execution" and f.basis > f.step and (
                is_call(review.action(trace, f.step)) or f.step in anchors.entry
            ))
        ):
            return Decision(f.step, "resolved_action", choices)
    for step in choices:
        if _linked(trace, step, selected, anchors):
            return Decision(step, "source_before_result", choices)
    return Decision(selected, "prior_selection", tuple(dict.fromkeys([*choices, selected])))
