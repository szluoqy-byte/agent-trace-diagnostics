"""Resolve review status from the saved diagnosis, source evidence and human decisions."""

from dataclasses import dataclass

from .engines.trace import ANALYSIS_KIND as PROCESS_QUALITY
from .evidence import root_evidence, step_references
from .lightweight import STRATEGY
from .modes import ENGINE_LABELS
from .review_evidence import cited_failure, linked_events, matches
from .review_risks import Risk, attribution_risks
from .synthesis import AGREEMENT_STATES, LEGACY_COMPARISON_ENGINES, project_synthesis, review_target


UNSETTLED_STATES = {"different", "unresolved", "incomplete"}
REVIEW_REASONS = {
    "different": "综合归因仍无法明确",
    "unresolved": "部分引擎未定位",
    "incomplete": "部分引擎未完成",
    "supplemental_origin": "补充定位的前序步骤需核实",
    "shared_review": "补充核对后的定位需复核",
    "missing_step": "未定位关键步骤",
    "incomplete_evidence": "部分引擎缺少原文引用",
    "no_high_support": "没有高置信度候选",
    "weak_selected_step": "当前关键步骤缺少高置信度支持",
    "conflicting_support": "高置信度候选仍有冲突",
    "missing_root": "缺少可核验的根因",
    "missing_engine_evidence": "选中的高置信度候选缺少原文引用",
    "incomplete_synthesis": "根因解释未完成",
    "later_failure": "后续另有执行故障",
    "possible_recovery": "异常后可能已恢复",
    "single": "仅有单路诊断",
    "missing_quote": "关键步骤缺少可核验的原文",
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


@dataclass(frozen=True)
class ReviewDecision:
    issue: str | None
    chain: list | None = None
    risks: tuple[Risk, ...] = ()
    basis: dict | None = None

    def project(self, report):
        """Display the verified link without rewriting a saved synthesis or its chosen step."""
        if not self.chain and not self.basis:
            return report
        synthesis = dict(report["synthesis"])
        if self.chain:
            synthesis["diagnosis"] = {**synthesis["diagnosis"], "causal_chain": self.chain}
        if self.basis and synthesis.get("critical_step") == self.basis["step"]:
            synthesis["attribution_basis"] = self.basis
        return {**report, "synthesis": synthesis}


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
    if synthesis.get("chronology") and not any(steps[name] == synthesis["critical_step"] for name in high):
        return "weak_selected_step"
    # In a high/high/low split, accept the synthesis tie-break even across steps.
    if len({steps[name] for name in high}) > 1 and sorted(levels.values()) != ["high", "high", "low"]:
        return "conflicting_support"
    return None if high & citing else "missing_engine_evidence"


def _two_of_three(steps, synthesis):
    levels = (synthesis.get("assessments") or {}).values()
    return (len(steps) == 3 and list(steps.values()).count(synthesis["critical_step"]) == 2
            and len(levels) == 3 and all(item["support"] == "high" for item in levels))


def review_decision(report, *, data=None, messages=None, step_count=None, content=None, role=None, load_trace=None):
    """Current workbench reports, including partial runs, use only final attribution risks."""
    saved = report.get("synthesis") or {}
    diagnosis = saved.get("diagnosis") or {}
    # Some exports have the final root and direct excerpts but no policy marker.
    direct = (diagnosis.get("root_cause") and not diagnosis.get("causal_chain")
              and not saved.get("assessments") and not saved.get("chronology"))
    if not report.get("comparison") or saved.get("strategy") == STRATEGY or direct:
        relations = {}
        risks = attribution_risks(report, data=data, messages=messages, step_count=step_count,
                                  content=content, role=role, load_trace=load_trace, relations=relations)
        basis = None
        if relations:
            basis = {"step": saved["critical_step"],
                     "reason": "".join(dict.fromkeys(item.reason for item in relations.values())),
                     "factors": [{"step": n, "explanation": item.effect} for n, item in sorted(relations.items())]}
        return ReviewDecision(risks[0].code if risks else None, risks=risks, basis=basis)
    return _historical_decision(report, data=data, messages=messages, step_count=step_count,
                                content=content, load_trace=load_trace)


def _historical_decision(report, *, data=None, messages=None, step_count=None, content=None, load_trace=None):
    """Preserve the support assessments and causal chains of the old model-based synthesis."""
    comparison = report.get("comparison") or {}
    state = comparison.get("state")
    check = report.get("attribution_check") or {}
    codes = [note.get("code") for note in check.get("notes") or []]
    saved = report.get("synthesis") or {}
    gap_only = state == "same_step" and set(codes) == {"incomplete_evidence"}
    if not gap_only and (codes or check.get("needs_review")):
        return ReviewDecision(next((code for code in codes if code and code != "incomplete_evidence"), "review"))
    if state not in AGREEMENT_STATES and state != "different":
        return ReviewDecision(state or "single")

    # Preserve existing waivers for legacy agreement reports with text-only conclusions.
    if (saved.get("strategy") != STRATEGY and state in AGREEMENT_STATES and not gap_only and "diagnosis" not in saved
            and (not check or saved.get("status") == "completed")):
        return ReviewDecision(None)
    if saved.get("status") != "completed":
        return ReviewDecision("different" if not saved and state == "different" else "incomplete_synthesis")

    runs = report.get("engine_runs") or {}
    names = comparison.get("engines") or LEGACY_COMPARISON_ENGINES
    if len(set(names)) < 2 or any((runs.get(name) or {}).get("status") != "completed" for name in names):
        return ReviewDecision("incomplete")
    engines = {name: report if name == comparison.get("primary") else runs[name].get("report") or {}
               for name in names}
    steps = {name: (engine.get("attribution") or {}).get("critical_step") for name, engine in engines.items()}
    messages = (report.get("input_snapshot") or {}).get("messages", (data or {}).get("messages", messages))
    if messages is not None:
        step_count = len(messages)
    if any(type(n) is not int or n < 0 or (step_count is not None and n >= step_count) for n in steps.values()):
        return ReviewDecision("unresolved")
    synthesis = project_synthesis(report, step_count=step_count).get("synthesis") or {}
    step = synthesis.get("critical_step")
    if (synthesis.get("chronology") or {}).get("origin"):
        return ReviewDecision("supplemental_origin")
    if synthesis.get("strategy") == STRATEGY and type(step) is int and step not in steps.values():
        return ReviewDecision("supplemental_origin")
    if type(step) is not int or step not in steps.values() or step != saved.get("critical_step"):
        return ReviewDecision("missing_root")
    if messages is not None:
        content = messages[step]["content"]
    citing = {name for name, engine in engines.items()
              if steps[name] == step and any(matches(ref, step, content) for ref in root_evidence(engine))}
    issue = _support_issue(state, steps, synthesis, citing)
    split = issue == "conflicting_support" and bool(citing) and _two_of_three(steps, synthesis)
    if issue and not split and issue != "missing_engine_evidence":
        return ReviewDecision(issue)
    diagnosis = synthesis.get("diagnosis") or {}
    if synthesis.get("strategy") == STRATEGY:
        # Local selection provides no confidence grades. Only original agreement can waive review.
        if not diagnosis.get("root_cause") or not any(
            ref.get("role") == "candidate" and matches(ref, step, content) for ref in synthesis.get("evidence") or []
        ):
            return ReviewDecision("missing_root")
        return ReviewDecision(issue)
    if not (diagnosis.get("root_cause") or "").strip() or not any(
        ref.get("role", "candidate") == "candidate" and matches(ref, step, content)
        for event in diagnosis.get("causal_chain") or [] if (ref := event.get("evidence"))
    ):
        return ReviewDecision("missing_root")
    if not issue:
        return ReviewDecision(None)

    if load_trace is not None:
        data = load_trace()
        messages = data.get("messages")
    if (not messages or any(n >= len(messages) for n in steps.values())
            or messages[step].get("content") != content):
        return ReviewDecision(issue)
    if split:
        chain = linked_events(data or {}, messages, synthesis, engines, steps)
        return ReviewDecision(None, chain) if chain else ReviewDecision(issue)
    if cited_failure(data or {}, messages, synthesis):
        return ReviewDecision(None)
    return ReviewDecision(issue)


def review_issue(report, **kwargs):
    return review_decision(report, **kwargs).issue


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


def review_reasons(report, *, messages=None, data=None, assessment=None):
    """Explain a pending AI decision from saved data, without changing its review status."""
    state = (report.get("comparison") or {}).get("state")
    check = report.get("attribution_check") or {}
    if not report.get("attribution") or state == "succeeded" or report.get("analysis_kind") == PROCESS_QUALITY:
        return []
    assessment = assessment or review_decision(report, messages=messages, data=data)
    issue = assessment.issue
    if not issue or issue == "missing_step":
        return []
    if assessment.risks:
        return [risk.note() for risk in assessment.risks]
    notes = []
    for note in check.get("notes") or []:
        if note.get("code") in {"shared_review", "incomplete_evidence"} and issue in {
            "later_failure", "possible_recovery", "missing_root", "missing_quote"
        }:
            continue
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
        if state == "different":
            message += "请核对哪个动作直接导致了业务偏差。"
        notes.append({"code": state, "message": message, "steps": list(dict.fromkeys(steps))})
    if not notes:
        message = "只有一路诊断，缺少其他引擎的交叉验证。请核对关键步骤和失败原因。" if not state else "请核对关键步骤和归因依据。"
        notes.append({"code": "single" if not state else "review", "message": message, "steps": []})
    return notes


def job_review_status(job, reviews, *, messages=None, data=None, assessment=None):
    if job["status"] != "completed":
        return None
    report = job.get("result") or {}
    if report.get("analysis_kind") == PROCESS_QUALITY or (report.get("comparison") or {}).get("state") == "succeeded":
        return "not_applicable"
    decision = reviews[0]["data"].get("decision") if reviews else None
    if decision:
        return decision
    if report.get("attribution"):
        messages = (report.get("input_snapshot") or {}).get("messages", (data or {}).get("messages", messages))
        step = review_target(report, step_count=len(messages) if messages is not None else None)[0].get("critical_step")
        if type(step) is not int or step < 0 or (messages is not None and step >= len(messages)):
            return "not_applicable"
    issue = (assessment or review_decision(report, messages=messages, data=data)).issue
    return None if issue else "waived"


def reviewed_report(job, reviews, data):
    """Common projection for the workbench and both report exports."""
    report = job.get("result")
    if not report or job["status"] != "completed":
        return report, None, []
    assessment = review_decision(report, data=data)
    status = job_review_status(job, reviews, data=data, assessment=assessment)
    reasons = [] if status else review_reasons(report, assessment=assessment)
    messages = (report.get("input_snapshot") or {}).get("messages", data.get("messages"))
    projected = project_synthesis(report, step_count=len(messages) if messages is not None else None,
                                  outcome=data.get("outcome"))
    return assessment.project(projected), status, reasons
