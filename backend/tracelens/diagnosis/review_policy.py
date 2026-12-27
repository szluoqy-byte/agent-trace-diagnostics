"""Resolve workbench review status from human decisions and engine agreement."""

from .engines.trace import ANALYSIS_KIND as PROCESS_QUALITY
from .evidence import root_evidence, step_references
from .modes import ENGINE_LABELS


AGREEMENT_STATES = {"aligned", "same_step"}
UNSETTLED_STATES = {"different", "unresolved", "incomplete"}
REVIEW_REASONS = {
    "different": "关键步骤有分歧",
    "unresolved": "部分引擎未定位",
    "incomplete": "部分引擎未完成",
    "missing_step": "未定位关键步骤",
    "incomplete_evidence": "部分引擎缺少原文引用",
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
    if decision:
        return decision
    return "waived" if comparison_state in AGREEMENT_STATES and not needs_review else None


def review_label(state, warning_code):
    """Brief label for task lists, without loading each full engine report."""
    code = warning_code or state or "single"
    return REVIEW_REASONS.get(code, "归因依据需核对")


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


def review_reasons(report):
    """Explain a pending AI decision from saved data, without changing its review status."""
    state = (report.get("comparison") or {}).get("state")
    check = report.get("attribution_check") or {}
    if not report.get("attribution") or state == "succeeded" or report.get("analysis_kind") == PROCESS_QUALITY:
        return []
    if review_status(state, needs_review=check.get("needs_review")) == "waived":
        return []
    notes = []
    for note in check.get("notes") or []:
        steps = note.get("steps") or []
        suffix = "、".join(f"#{step}" for step in steps)
        item = {**note, "steps": steps, "message": (note["message"] + " " + suffix).strip()}
        if state == "same_step" and note.get("code") == "incomplete_evidence":
            item = _evidence_gap(report, item)
        notes.append(item)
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


def job_review_status(job, reviews):
    if job["status"] != "completed":
        return None
    report = job.get("result") or {}
    if report.get("analysis_kind") == PROCESS_QUALITY:
        return "not_applicable"
    comparison = report.get("comparison") or {}
    decision = reviews[0]["data"].get("decision") if reviews else None
    return review_status(comparison.get("state"), decision,
                         needs_review=(report.get("attribution_check") or {}).get("needs_review"))
