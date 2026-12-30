"""Paired C0 versus risk-only review audit, using immutable R107 results and prior explanation grades."""

from .conclusion_replay import baseline_issue, grade
from tracelens.diagnosis.review_policy import review_decision
from tracelens.diagnosis.synthesis import review_target


def predict(report, data):
    """No labels or judges here. One row for every requested mode, including technical failures."""
    if not report:
        return dict(failed=True, step=None, baseline=False, candidate=False, old_issue=None, issues=[])
    messages = (report.get("input_snapshot") or {}).get("messages", data["messages"])
    step = review_target(report, step_count=len(messages), outcome=data["outcome"])[0].get("critical_step")
    if type(step) is not int or not 0 <= step < len(messages):
        return dict(failed=False, step=None, baseline=False, candidate=False, old_issue=None, issues=[])
    previous = baseline_issue(report, data)
    decision = review_decision(report, data=data)
    return dict(failed=False, step=step, baseline=previous is None, candidate=decision.issue is None,
                old_issue=previous, issues=[r.code for r in decision.risks])


def compare(predictions, labels, assessments):
    """Keep exact-step errors, strict passes, and adverse explanation grades separate."""
    gold = {k: v["gold"] for k, v in labels.items()}
    result = grade(predictions, gold)
    if assessments.keys() != gold.keys():
        raise ValueError("Expected one assessment entry per prediction ID, including absent explanations")
    located = {k for k, row in predictions.items() if row["step"] is not None and not row["failed"]}
    text = {k for k, v in labels.items() if v["kind"] == "text"}
    exact = {k for k in located if predictions[k]["step"] == gold[k]}
    strict = {k for k in exact & text if assessments[k] == "A111"}
    wrong = {k for k in text & located if assessments[k].startswith("W")}
    unsupported = {k for k in located if assessments[k][2:3] == "0"}
    out = {key: val for key, val in result.items() if key not in ("baseline", "candidate")}
    out.update(text=len(text), strict=len(strict), wrong_reason=len(wrong), unsupported=len(unsupported))
    for policy in ("baseline", "candidate"):
        selected = {k for k in located if predictions[k][policy]}
        metrics = result[policy]
        for key in ("review", "correct_in_review", "recommended", "correct_recommended", "wrong_recommended"):
            out[f"{policy}_{key}"] = metrics[key]
        out[f"{policy}_strict_in_review"] = len(strict - selected)
        out[f"{policy}_wrong_reason_recommended"] = len(wrong & selected)
        out[f"{policy}_unsupported_recommended"] = len(unsupported & selected)
    for code, reasons in {
        "insufficient": {"missing_root", "missing_quote", "incomplete_synthesis"},
        "conflict": {"different"}, "later_failure": {"later_failure"}, "recovery": {"possible_recovery"},
    }.items():
        out[code] = sum(bool(reasons.intersection(predictions[k]["issues"])) for k in located)
    return out
