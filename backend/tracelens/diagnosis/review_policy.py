"""Resolve review status from the saved diagnosis, source evidence and human decisions."""

from .engines.trace import ANALYSIS_KIND as PROCESS_QUALITY
from .evidence import root_evidence, step_references
from .modes import ENGINE_LABELS
from .synthesis import AGREEMENT_STATES, LEGACY_COMPARISON_ENGINES, project_synthesis


UNSETTLED_STATES = {"different", "unresolved", "incomplete"}
REVIEW_REASONS = {
    "different": "关键步骤有分歧",
    "unresolved": "部分引擎未定位",
    "incomplete": "部分引擎未完成",
    "missing_step": "未定位关键步骤",
    "incomplete_evidence": "部分引擎缺少原文引用",
    "no_high_support": "没有高置信度候选",
    "conflicting_support": "高置信度候选仍有冲突",
    "missing_root": "缺少可核验的根因",
    "missing_engine_evidence": "选中的高置信度候选缺少原文引用",
    "incomplete_synthesis": "综合分析未完成",
    "later_failure": "调用后另有异常",
    "possible_recovery": "异常后可能已恢复",
    "single": "仅有单路诊断",
}


def active_reviews(history):
    """Return the decisions since the latest reset event."""
    for index, review in enumerate(history):
        if review["data"].get("decision") == "reset":
            return history[:index]
    return history


def valid_review_step(step, messages, algorithm):
    if step is None:
        return True
    if type(step) is not int or not 0 <= step < len(messages):
        return False
    if algorithm in {"AgentDebugX", "CHIEF"}:
        return True
    from .engines.trajdebug.input import can_attribute

    message = messages[step]
    return can_attribute(message["role"], message.get("judgable"))


def review_status(comparison_state, decision=None, *, needs_review=False):
    """Original agreement rule for historical pattern analysis and legacy reports."""
    if decision:
        return decision
    return "waived" if comparison_state in AGREEMENT_STATES and not needs_review else None


def review_label(code):
    """Brief label for task lists."""
    return REVIEW_REASONS.get(code, "归因依据需核对")


def _matches(ref, step, content):
    quote = ref.get("quote")
    return (type(ref.get("step")) is int and ref["step"] == step and ref.get("original_matched") is True
            and ref.get("source_kind") in (None, "original") and isinstance(quote, str) and quote.strip()
            and (content is None or quote in content))


def _support_issue(state, steps, synthesis, citing):
    if state in AGREEMENT_STATES:
        return None if len(set(steps.values())) == 1 and len(citing) >= 2 else "incomplete_evidence"

    assessments = synthesis.get("assessments") or {}
    if set(assessments) != set(steps):
        return "different"
    levels = {name: item["support"] for name, item in assessments.items()}
    high = {name for name, level in levels.items() if level == "high"}
    if not high:
        return "no_high_support"
    # In a high/high/low split, accept the synthesis tie-break even across steps.
    if len({steps[name] for name in high}) > 1 and sorted(levels.values()) != ["high", "high", "low"]:
        return "conflicting_support"
    return None if high & citing else "missing_engine_evidence"


def review_issue(report, *, messages=None, step_count=None, content=None):
    """Return the reason for manual review, or None when the AI result can stand.

    A verified synthesis excerpt can establish the cause but cannot substitute for
    a participating engine's own citation. Never count historical reference runs.
    """
    comparison = report.get("comparison") or {}
    state = comparison.get("state")
    check = report.get("attribution_check") or {}
    codes = [note.get("code") for note in check.get("notes") or []]
    gap_only = state == "same_step" and set(codes) == {"incomplete_evidence"}
    if not gap_only and (codes or check.get("needs_review")):
        return next((code for code in codes if code and code != "incomplete_evidence"), "review")
    if state not in AGREEMENT_STATES and state != "different":
        return state or "single"

    saved = report.get("synthesis") or {}
    # Preserve existing waivers for legacy agreement reports with text-only conclusions.
    if (state in AGREEMENT_STATES and not gap_only and "diagnosis" not in saved
            and (not check or saved.get("status") == "completed")):
        return None
    if saved.get("status") != "completed":
        return "different" if not saved and state == "different" else "incomplete_synthesis"

    runs = report.get("engine_runs") or {}
    names = comparison.get("engines") or LEGACY_COMPARISON_ENGINES
    if len(set(names)) < 2 or any((runs.get(name) or {}).get("status") != "completed" for name in names):
        return "incomplete"
    engines = {name: report if name == comparison.get("primary") else runs[name].get("report") or {}
               for name in names}
    steps = {name: (engine.get("attribution") or {}).get("critical_step") for name, engine in engines.items()}
    messages = (report.get("input_snapshot") or {}).get("messages", messages)
    if messages is not None:
        step_count = len(messages)
    if any(type(n) is not int or n < 0 or (step_count is not None and n >= step_count) for n in steps.values()):
        return "unresolved"
    synthesis = project_synthesis(report, step_count=step_count).get("synthesis") or {}
    step = synthesis.get("critical_step")
    if type(step) is not int or step not in steps.values() or step != saved.get("critical_step"):
        return "missing_root"
    if messages is not None:
        content = messages[step]["content"]
    citing = {name for name, engine in engines.items()
              if steps[name] == step and any(_matches(ref, step, content) for ref in root_evidence(engine))}
    if issue := _support_issue(state, steps, synthesis, citing):
        return issue
    diagnosis = synthesis.get("diagnosis") or {}
    if not (diagnosis.get("root_cause") or "").strip() or not any(
        ref.get("role", "candidate") == "candidate" and _matches(ref, step, content)
        for event in diagnosis.get("causal_chain") or [] if (ref := event.get("evidence"))
    ):
        return "missing_root"
    return None


def _engine_reports(report):
    primary = report["comparison"].get("primary")
    for name, run in (report.get("engine_runs") or {}).items():
        engine = report if name == primary else run.get("report") or {}
        yield ENGINE_LABELS.get(name, name), engine if run.get("status") == "completed" else None


def _evidence_gap(report, note):
    """Describe the engine's own evidence before any synthesis fallback excerpts."""
    gaps = []
    for label, engine in _engine_reports(report):
        if not engine or root_evidence(engine):
            continue
        step = (engine.get("attribution") or {}).get("critical_step")
        refs = [ref for ref in step_references(engine) if ref.get("step") == step]
        if refs and all(ref.get("source_kind") == "compressed" for ref in refs):
            reason = "的引用只匹配到压缩文本"
        elif refs:
            reason = "的引用未匹配到原文"
        else:
            reason = "没有提供该步的原文引用"
        gaps.append(label + " " + reason)
    if not gaps:
        return note
    steps = note.get("steps") or []
    target = f"步骤 #{steps[0]}" if steps else "同一步骤"
    return {**note, "message": f"各引擎均指向{target}，但 " + "，".join(gaps) + "。请核对该步原文。"}


def review_reasons(report, *, messages=None):
    """Explain a pending AI decision from saved data, without changing its review status."""
    state = (report.get("comparison") or {}).get("state")
    check = report.get("attribution_check") or {}
    if not report.get("attribution") or state == "succeeded" or report.get("analysis_kind") == PROCESS_QUALITY:
        return []
    issue = review_issue(report, messages=messages)
    if not issue:
        return []
    notes = []
    for note in check.get("notes") or []:
        steps = note.get("steps") or []
        suffix = "、".join(f"#{step}" for step in steps)
        item = {**note, "steps": steps, "message": (note["message"] + " " + suffix).strip()}
        if state == "same_step" and note.get("code") == "incomplete_evidence":
            item = _evidence_gap(report, item)
        notes.append(item)
    if issue in REVIEW_REASONS and issue not in UNSETTLED_STATES and issue != "single" and issue not in {
        note["code"] for note in notes
    }:
        notes.append({"code": issue, "message": review_label(issue) + "，请核对关键步骤与失败原因。", "steps": []})
    if state in UNSETTLED_STATES:
        positions, steps = [], []
        for label, engine in _engine_reports(report):
            if engine is None:
                positions.append(label + " 未完成")
                continue
            step = (engine.get("attribution") or {}).get("critical_step")
            if type(step) is int and step >= 0:
                positions.append(f"{label} #{step}")
                steps.append(step)
            else:
                positions.append(label + " 未定位")
        message = REVIEW_REASONS[state] + "。" + ("、".join(positions) + "。" if positions else "")
        notes.append({"code": state, "message": message, "steps": list(dict.fromkeys(steps))})
    if not notes:
        message = "只有一路诊断，缺少其他引擎的交叉验证。请核对关键步骤和失败原因。" if not state else "请核对关键步骤和归因依据。"
        notes.append({"code": "single" if not state else "review", "message": message, "steps": []})
    return notes


def job_review_status(job, reviews, *, messages=None):
    if job["status"] != "completed":
        return None
    report = job.get("result") or {}
    if report.get("analysis_kind") == PROCESS_QUALITY:
        return "not_applicable"
    decision = reviews[0]["data"].get("decision") if reviews else None
    return decision or (None if review_issue(report, messages=messages) else "waived")
