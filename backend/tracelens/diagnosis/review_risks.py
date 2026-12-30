"""Read-only review of the final attribution. Never select or generate a diagnosis."""

import re
from dataclasses import dataclass
from types import SimpleNamespace

from tracelens.trajectories.diagnostic_content import obj

from .attribution_check import _CALL, _OK, observation
from .attribution_resolution import SAME_EVENT, SAVED_CHAIN, resolve
from .evidence import root_evidence
from .review_evidence import _execution, _same_failure, anchored


@dataclass(frozen=True)
class Risk:
    code: str
    steps: tuple[int, ...]

    def note(self):
        root, *others = self.steps
        target = "、".join(f"#{step}" for step in others)
        message = {
            "missing_root": f"步骤 #{root} 只有定位，缺少可核验的根因。请补充导致业务偏差的原因。",
            "incomplete_synthesis": f"步骤 #{root} 的根因解释未完成。请核对原文并补充原因。",
            "missing_quote": f"步骤 #{root} 的根因缺少能在该步原文中核实的引文。请核对所选动作或执行结果。",
            "different": f"步骤 #{root} 和 {target} 的归因冲突仍未解决。请对照原文，确认应优先修正哪个动作才能避免业务偏差。",
            "later_failure": f"步骤 #{root} 之后，{target} 另有执行异常。请核实交付是否因后续故障中断。",
            "possible_recovery": f"步骤 #{root} 的问题在 {target} 有恢复迹象。请核对原异常是否仍影响交付。",
        }[self.code]
        return {"code": self.code, "steps": list(self.steps), "message": message}


def _candidates(report):
    primary = report["comparison"].get("primary")
    for name, run in (report.get("engine_runs") or {}).items():
        if run.get("status") != "completed":
            continue
        member = report if name == primary else run.get("report") or {}
        attribution = member.get("attribution") or {}
        if (member.get("root_selection") or {}).get("explanation_status") == "step_only":
            continue
        yield attribution.get("critical_step"), (attribution.get("summary") or "").strip(), root_evidence(member)


def _cited(refs, step, content):
    return any(r.get("role") in (None, "candidate") and anchored(r, step, content) for r in refs)


def _linked(synthesis, messages, step, other, refs):
    """Require two actual events in the saved chain, not just a list of excerpts."""
    linked = set()
    for event in (synthesis.get("diagnosis") or {}).get("causal_chain") or []:
        ref = event.get("evidence") or {}
        n = ref.get("step")
        if (not event.get("event") or type(n) is not int or n not in (step, other) or ref.get("role") != "candidate"
                or not anchored(ref, n, messages[n]["content"])):
            continue
        if n == step or any(r.get("quote") == ref["quote"] for r in refs):
            linked.add(n)
    return linked == {step, other}


def _spans(trace):
    """Resolve primary addresses once. Ambiguous mappings cannot prove a link."""
    if not trace:
        return {}
    by_id = {span.span_id: span for span in trace.spans}
    ids = {}
    for edge in trace.step_sources:
        if edge.primary:
            ids.setdefault(edge.step, set()).add(edge.span_id)
    return {n: by_id.get(next(iter(keys))) for n, keys in ids.items() if len(keys) == 1}


def _same_event(messages, spans, step, other):
    left, right = spans.get(step), spans.get(other)
    if left and right:
        return left.span_id == right.span_id or _same_failure(left, right) or _same_failure(right, left)
    a, b = messages[step], messages[other]
    return (a.get("role") == b.get("role") == "tool" and a.get("name") and a["name"] == b.get("name")
            and a["content"] == b["content"] and _request(a, None) and _observation(a)[1])


def _observation(message):
    """Do not interpret error examples inside a successful JSON result as faults."""
    role, text = message.get("role"), message.get("content", "")
    if role == "tool" and text.lstrip().startswith("{"):
        result = obj(text)
        if result:
            status = result.get("status")
            if result.get("success") is True or status in ("success", "completed", "ok"):
                return "success", False
            failed = result.get("success") is False or status in ("failed", "error", "timeout", "aborted")
            return text[:1024], failed or bool(result.get("error"))
    return observation(SimpleNamespace(role=role, content=text))


def _request(message, span):
    if span and span.input:
        return span.input
    body = obj(message["content"]) if message["content"].lstrip().startswith("{") else {}
    for key in ("arguments", "input", "request", "params"):
        if body.get(key):
            return body[key]


def _own_receipt(root, event):
    """Do not count an explicit result of the selected call as another invocation."""
    if not root["content"].lstrip().startswith("{") or not event["content"].lstrip().startswith("{"):
        return False
    call_id = obj(event["content"]).get("tool_call_id")
    if not call_id:
        return False
    calls = obj(root["content"]).get("tool_calls")
    return isinstance(calls, list) and any(isinstance(c, dict) and c.get("id") == call_id for c in calls)


def _recovery(root, event, selected, later):
    if root.get("role") != "tool" or event.get("role") != "tool" or not root.get("name"):
        return False
    if root["name"] != event.get("name"):
        return False
    if selected and later and (selected.operation != later.operation or selected.name != later.name):
        return False
    before, after = _request(root, selected), _request(event, later)
    # Same display name alone does not establish the same operation.
    return bool(before and before == after)


def _later_call(selected, later):
    if not selected or not later:
        return True
    if (selected.span_id == later.span_id or selected.span_id == later.parent_span_id
            or later.span_id == selected.parent_span_id):
        return False
    end, start = selected.end_time_unix_nano, later.start_time_unix_nano
    return end is None or start is None or end <= start


_STEP = re.compile(r"(?:步骤|\bstep|#)\s*#?(\d{1,9})(?!\d)", re.I)
_REPAIRED = re.compile(r"(?:修复|解决|纠正|修正)了(?:这|该|此|上述|原)|(?:已恢复|重试成功)|"
                       r"\b(?:fixed|resolved|corrected) (?:this|the|that)\b|\bretry succeeded\b", re.I)
_UNCERTAIN = re.compile(r"未|没|无法|不能|尚可|建议|如果|假如|尝试|是否|可以|可能|"
                        r"\b(?:no|not|never|could|would|might|if|should|whether|try)\b", re.I)


def _cited_repair(cause, evidence, step):
    """An explicit statement of a later repair must point to a retrievable action."""
    for sentence in re.split(r"[。；;\n]|\.\s", cause):
        if not _REPAIRED.search(sentence) or _UNCERTAIN.search(sentence):
            continue
        targets = {int(n) for n in _STEP.findall(sentence) if int(n) > step}
        if len(targets) == 1:
            for ref in evidence:
                if (ref.get("role") in ("support", "context", None)
                        and type(ref.get("step")) is int and ref["step"] in targets):
                    yield ref


def _execution_risks(messages, step, spans, repairs):
    root = messages[step]
    text, failed = _observation(root)
    call = root.get("role") == "assistant" and not failed and _CALL.search(text)
    selected = spans.get(step)
    failures, recovered = [], None
    for ref in repairs:
        n = ref["step"]
        if (type(n) is int and n < len(messages) and messages[n].get("role") in ("tool", "assistant")
                and anchored(ref, n, messages[n]["content"]) and not _observation(messages[n])[1]
                and _later_call(selected, spans.get(n))):
            recovered = n
            break
    if not call and not (failed and root.get("role") == "tool"):
        if recovered is not None:
            yield Risk("possible_recovery", (step, recovered))
        return
    for index in range(step + 1, len(messages)):
        event = messages[index]
        if event.get("role") not in ("assistant", "tool"):
            continue
        detail, error = _observation(event)
        later = spans.get(index)
        if not _later_call(selected, later):
            continue
        if error:
            if len(failures) >= 3 or _same_event(messages, spans, step, index) or (call and _own_receipt(root, event)):
                continue
            # A tool failure followed by another error requires evidence of a
            # separate operation. Nested spans may finish in a different order.
            if not call and (not root.get("name") or not event.get("name")
                             or root["name"] == event["name"] or detail == text):
                continue
            if any(_same_event(messages, spans, previous, index) for previous in failures):
                continue
            failures.append(index)
        elif _OK.search(detail) and event.get("role") == "tool":
            if failed and recovered is None and _recovery(root, event, selected, later):
                recovered = index
            # A later transient error that was itself retried successfully
            # should not be offered as an alternative cause of the failure.
            failures = [n for n in failures if not (_later_call(spans.get(n), later)
                        and _recovery(messages[n], event, spans.get(n), later))]
    if failures:
        yield Risk("later_failure", (step, *failures))
    if recovered is not None:
        yield Risk("possible_recovery", (step, recovered))


def attribution_risks(report, *, data=None, messages=None, step_count=None, content=None, role=None,
                      load_trace=None, relations=None):
    """Use the execution snapshot, loading it lazily for cross-step checks in lists."""
    data = data or {}
    messages = (report.get("input_snapshot") or {}).get("messages", data.get("messages", messages))
    if messages is not None:
        step_count = len(messages)
    multi = bool(report.get("comparison"))
    saved = report.get("synthesis") or {}
    selected = saved if multi else report.get("attribution") or {}
    step = selected.get("critical_step")
    if type(step) is not int or step < 0 or (step_count is not None and step >= step_count):
        return (Risk("missing_step", ()),)
    if multi and saved.get("status") != "completed":
        return (Risk("incomplete_synthesis", (step,)),)
    cause = (saved.get("diagnosis") or {}).get("root_cause") if multi else selected.get("summary")
    explanation = saved if multi else report.get("root_selection") or {}
    if not (cause or "").strip() or explanation.get("explanation_status") == "step_only":
        return (Risk("missing_root", (step,)),)
    if messages is not None:
        content = messages[step]["content"]
        role = messages[step].get("role")
    evidence = (saved if multi else report).get("evidence") or []
    refs = ([r for r in evidence if r.get("role") == "candidate"]
            if multi else root_evidence(report))
    if role in ("system", "user") or not _cited(refs, step, content):
        return (Risk("missing_quote", (step,)),)

    candidates = list(_candidates(report)) if multi else []
    same = {summary for n, summary, quotes in candidates if n == step and _cited(quotes, n, content)}
    same.add(cause.strip())
    rivals = [(n, quotes) for n, summary, quotes in candidates
              if type(n) is int and n >= 0 and n != step and quotes and summary and summary not in same]
    repairs = tuple(_cited_repair(cause, evidence, step))
    # Lists have only the selected text. This is a cheap prefilter, never a veto.
    # Check the real role, operation and results against the snapshot below.
    text, failed = _observation({"role": role or "tool", "content": content})
    follow_up = repairs or (role != "assistant" and failed) or (role != "tool" and _CALL.search(text))
    if not rivals and not follow_up:
        return ()
    captured = content.startswith("[Span]\n")
    if load_trace and (messages is None or (captured and not data.get("deepagent"))):
        data = load_trace()
        if messages is None:
            messages = data.get("messages")
    if not messages or step >= len(messages) or messages[step]["content"] != content:
        return (Risk("missing_quote", (step,)),)
    trace = _execution(data, messages) if captured else None
    spans = _spans(trace)
    risks = list(_execution_risks(messages, step, spans, repairs)) if follow_up else []
    conflict = []
    for other, citations in rivals:
        if (other >= len(messages) or messages[other].get("role") in ("system", "user")
                or not _cited(citations, other, messages[other]["content"])):
            continue
        if any(other in risk.steps for risk in risks):
            continue
        if _same_event(messages, spans, step, other):
            relation = SAME_EVENT
        elif _linked(saved, messages, step, other, citations):
            relation = SAVED_CHAIN
        else:
            relation = resolve(trace, spans, messages, step, other, refs, citations, evidence)
        if relation and relations is not None:
            relations[other] = relation
        if not relation and other not in conflict:
            conflict.append(other)
    if conflict:
        # Multiple members may quote different details of the same step.
        # One unexplained alternative still requires a decision.
        if relations is not None:
            for n in conflict:
                relations.pop(n, None)
        risks.append(Risk("different", (step, *conflict)))
    return tuple(risks)
