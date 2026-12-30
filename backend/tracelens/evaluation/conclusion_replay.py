"""Offline recommendation experiment on fixed R107 reports. No inference or job updates.

Only use multiple revisions in development. Hold out one revision for aggregate
validation. Grading is separate and never passed to the recommendation policy.
"""

from itertools import combinations

from tracelens.diagnosis.evidence import root_evidence
from tracelens.diagnosis.review_evidence import anchored, corroborated, execution_support
from tracelens.diagnosis.lightweight import STRATEGY
from tracelens.diagnosis.review_policy import _historical_decision
from tracelens.diagnosis.synthesis import preferred_report, review_target


FROZEN = 7
_CHECKS = {"event_check", "timeline", "review_chain", "review_neutral"}


def _excerpts(member, step, content, version):
    selection = member.get("root_selection") or {}
    if (selection.get("original_cited") is not True or selection.get("changed")
            or selection.get("original_step") != step):
        return
    for ref in root_evidence(member):
        # Role-tagged excerpts were attached during the shared review.
        if version >= 5 and (ref.get("role") or selection.get("explanation_status") == "step_only"):
            continue
        if anchored(ref, step, content):
            quote = ref["quote"]
            start = ref.get("start", content.find(quote))
            yield start, start + len(quote), quote


def _distinct(members, step, content, version, selected=()):
    """A pair of separate, non-nested excerpts from two unchanged engines."""
    cited = {(r.get("start", content.find(r["quote"])), r["quote"]) for r in selected}
    groups = [list(_excerpts(member, step, content, version)) for member in members]
    for left, right in combinations(groups, 2):
        for start, end, a in left:
            for other, stop, b in right:
                if version >= 5 and cited and (start, a) not in cited and (other, b) not in cited:
                    continue
                if (end <= other or stop <= start) and a.strip() not in b.strip() and b.strip() not in a.strip():
                    return True
    return False


def _owns_pair(report, owner, messages, pair, version):
    name = report["synthesis"].get("preferred_engine")
    run = (report.get("engine_runs") or {}).get(name) or {}
    if not name or run.get("status") != "completed" or any(r.get("engine") != name for r in pair):
        return False
    if version < 6:
        return True
    originals = set()
    for ref in owner.get("evidence") or []:
        n = ref.get("step")
        if type(n) is not int or not 0 <= n < len(messages) or not ref.get("original_matched"):
            continue
        if version >= 7 and not anchored(ref, n, messages[n]["content"]):
            continue
        originals.add((n, ref.get("start"), ref["quote"]))
    return all((r.get("step"), r.get("start"), r.get("quote")) in originals for r in pair)


def _witness(messages, step, refs, supports, checked, version):
    content = messages[step]["content"]
    for ref in supports:
        n = ref.get("step")
        if type(n) is not int or n == step or not 0 <= n < len(messages):
            continue
        source = messages[n]
        if (not anchored(ref, n, source["content"]) or ref["quote"].strip() in content
                or any(r["quote"].strip() in ref["quote"] for r in refs)):
            continue
        if source.get("role") in ("assistant", "tool"):
            return n
        # A checked prior constraint can support a decision but is never an execution receipt.
        if (checked and n < step and source.get("role") in ("user", "system")
                and messages[step].get("role") == "assistant" and not content.startswith("[Span]\n")
                and (version < 7 or messages[step].get("judgable") is not False)
                and any(content.find(r["quote"]) == r.get("start")
                        and (version < 7 or r["quote"].strip() not in source["content"]) for r in refs)):
            return n
    return None


def _upstream(messages, step, other, members, rivals, version):
    """One later competitor without a corroborator. Shared candidate lists are only a veto."""
    if len(rivals) != 1 or messages[step].get("role") != "assistant":
        return False
    rival, = rivals
    if (not step < rival < len(messages) or messages[rival].get("role") != "assistant"
            or (version >= 7 and messages[rival]["content"].startswith("[Span]\n"))):
        return False
    if version >= 4 and _distinct(members, rival, messages[rival]["content"], version):
        return False
    if other < step and messages[other].get("role") not in ("system", "user", "tool"):
        return False
    for member in members:
        selection = member.get("root_selection") or {}
        original = selection.get("original_step")
        if ((version >= 7 and selection.get("version") != "r107")
                or not any(type(n) is int and n == step for n in selection.get("candidates") or [])
                or (type(original) is int and original < step)):
            return False
        if (member.get("attribution") or {}).get("critical_step") == rival:
            if any(ref.get("role") == "support" for ref in member.get("evidence") or []):
                return False
    return True


def _paired(report, messages, step, refs, supports, members, rivals, version):
    synthesis = report.get("synthesis") or {}
    owner = preferred_report(report, synthesis) if report.get("comparison") else report
    if not owner:
        return False
    selection = owner.get("root_selection") or {}
    source = None
    if version >= 2 and selection.get("version") == "r107":
        bound = ((owner.get("attribution") or {}).get("critical_step") == step
                 and selection.get("explanation_status") != "step_only"
                 and (not report.get("comparison") or _owns_pair(report, owner, messages, refs + supports, version)))
        if not bound and version >= 6:
            return False
        if bound:
            source = selection.get("source")
    other = _witness(messages, step, refs, supports, source in _CHECKS, version)
    if other is None:
        return False
    if not rivals:
        return True
    if version < 3 or (version >= 6 and report["comparison"].get("state") != "different"):
        return False
    if source not in _CHECKS and not (version >= 4 and source == "causal" and other in rivals):
        return False
    return _upstream(messages, step, other, members, rivals, version)


def baseline_issue(report, data):
    """Frozen C0. Do not call the live recommendation rule when replaying C0–C7."""
    comparison = report.get("comparison") or {}
    saved = report.get("synthesis") or {}
    selection = report.get("root_selection") or {}
    if not (saved.get("strategy") == STRATEGY and saved.get("selection_policy") or not comparison and selection):
        return _historical_decision(report, data=data).issue

    messages = (report.get("input_snapshot") or {}).get("messages", data["messages"])
    step = (saved if comparison else report["attribution"]).get("critical_step")
    if type(step) is not int or not 0 <= step < len(messages):
        return "missing_step"
    content = messages[step]["content"]
    check = report.get("attribution_check") or {}
    codes = [note.get("code") for note in check.get("notes") or []]
    for code in codes:
        if code not in {"shared_review", "incomplete_evidence"}:
            return code or "review"
    if not codes and check.get("needs_review"):
        return "review"
    if comparison:
        if saved.get("status") != "completed":
            return "incomplete_synthesis"
        members = [report if name == comparison.get("primary") else run["report"]
                   for name, run in report["engine_runs"].items() if run.get("status") == "completed"]
        cause = (saved.get("diagnosis") or {}).get("root_cause")
        refs = [r for r in saved.get("evidence") or [] if r.get("role") == "candidate"]
    else:
        members = [report]
        cause = report["attribution"].get("summary")
        refs = root_evidence(report)
    if not (cause or "").strip() or (not comparison and selection.get("explanation_status") == "step_only"):
        return "missing_root"
    refs = [r for r in refs if anchored(r, step, content)]
    supported = original = 0
    rivals = {}
    for member in members:
        selected = member.get("root_selection") or {}
        head = (member.get("attribution") or {}).get("critical_step")
        if type(head) is not int or selected.get("explanation_status") == "step_only":
            continue
        quotes = root_evidence(member)
        if head != step:
            rivals.setdefault(head, []).extend(quotes)
        elif any(anchored(r, step, content) for r in quotes):
            supported += 1
            if not selected.get("changed") and selected.get("original_step", head) == head:
                original += int(selected.get("original_cited") is True)
    if not refs or not supported:
        return "missing_quote"
    if not rivals and original >= 2:
        return None
    supports = [r for r in (saved if comparison else report).get("evidence") or [] if r.get("role") == "support"]
    if not rivals and corroborated(messages, step, refs, supports):
        return None
    if content.startswith(("[Span]\n", "{")) and execution_support(data, messages, step, refs, rivals):
        return None
    if rivals:
        return "different"
    if not comparison:
        return "missing_support"
    if "shared_review" in codes:
        return "shared_only"
    state = comparison.get("state")
    return state if state in {"different", "unresolved", "incomplete"} else "incomplete_evidence"


def recommended(report, data, *, version):
    """Test the recommendation only. Treat absent, failed and unlocated results as unselected."""
    if type(version) is not int or not 0 <= version <= FROZEN:
        raise ValueError("Unknown recommendation revision")
    if not report or not report.get("attribution") or data.get("outcome") != "failed":
        return False
    issue = baseline_issue(report, data)
    comparison = report.get("comparison") or {}
    saved = report.get("synthesis") or {}
    policy = saved.get("selection_policy") if comparison else (report.get("root_selection") or {}).get("version")
    if not version or policy != "r107":
        return issue is None

    if issue not in (None, "shared_only", "missing_support", "different", "incomplete_evidence",
                     "incomplete", "unresolved"):
        return False
    messages = (report.get("input_snapshot") or {}).get("messages", data["messages"])
    step = review_target(report, step_count=len(messages))[0].get("critical_step")
    if type(step) is not int or not 0 <= step < len(messages):
        return False
    content = messages[step]["content"]
    if comparison:
        members = [report if name == comparison.get("primary") else run.get("report") or {}
                   for name, run in report["engine_runs"].items() if run.get("status") == "completed"]
        evidence = saved.get("evidence") or []
        refs = [r for r in evidence if r.get("role") == "candidate"]
    else:
        members, evidence, refs = [report], report.get("evidence") or [], root_evidence(report)
    refs = [r for r in refs if anchored(r, step, content)]
    if not refs:
        return False
    rivals = {}
    for member in members:
        head = (member.get("attribution") or {}).get("critical_step")
        if (type(head) is int and head != step
                and (member.get("root_selection") or {}).get("explanation_status") != "step_only"):
            rivals.setdefault(head, []).extend(root_evidence(member))
    if not rivals and _distinct(members, step, content, version, refs):
        return True
    execution = content.startswith(("[Span]\n", "{"))
    supports = [r for r in evidence if r.get("role") == "support"]
    if (supports and not (execution and rivals)
            and _paired(report, messages, step, refs, supports, members, rivals, version)):
        return True
    return execution and execution_support(data, messages, step, refs, rivals)


def predict(report, data, *, version):
    """Freeze step and both flags before grading. A failed engine stays a failed engine."""
    if not report:
        return dict(failed=True, step=None, baseline=False, candidate=False)
    messages = (report.get("input_snapshot") or {}).get("messages", data["messages"])
    step = review_target(report, step_count=len(messages), outcome=data.get("outcome"))[0].get("critical_step")
    return dict(failed=False, step=step, baseline=recommended(report, data, version=0),
                candidate=recommended(report, data, version=version))


def grade(predictions, gold):
    """One mode and one prediction per trace, including failures. No imputation or duplicates."""
    if predictions.keys() != gold.keys() or not all(type(n) is int and n >= 0 for n in gold.values()):
        raise ValueError("Expected matching prediction IDs and integer reference steps")
    correct = {key for key, row in predictions.items()
               if not row["failed"] and type(row["step"]) is int and row["step"] == gold[key]}
    located = {key for key, row in predictions.items()
               if not row["failed"] and type(row["step"]) is int and row["step"] >= 0}
    baseline = {key for key in located if predictions[key]["baseline"]}
    candidate = {key for key in located if predictions[key]["candidate"]}

    def metrics(selected):
        hits = len(selected & correct)
        return dict(recommended=len(selected), correct_recommended=hits, wrong_recommended=len(selected) - hits,
                    correct_in_review=len(correct) - hits, review=len(located - selected),
                    precision=hits / len(selected) if selected else None,
                    recall=hits / len(correct) if correct else None)

    failed = sum(row["failed"] for row in predictions.values())
    added, removed = candidate - baseline, baseline - candidate
    return dict(total=len(gold), failed=failed, unlocated=len(gold) - failed - len(located), correct=len(correct),
                baseline=metrics(baseline), candidate=metrics(candidate),
                added_correct=len(added & correct), added_wrong=len(added - correct),
                removed_correct=len(removed & correct), removed_wrong=len(removed - correct))
