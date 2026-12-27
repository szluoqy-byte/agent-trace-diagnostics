"""Resolve workbench review status from human decisions and engine agreement."""

from .engines.trace import ANALYSIS_KIND as PROCESS_QUALITY


AGREEMENT_STATES = {"aligned", "same_step"}
UNSETTLED_STATES = {"different", "unresolved", "incomplete"}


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
