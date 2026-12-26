"""Check if a contested explanation changes a well-supported clarification."""

from typing import Literal

from pydantic import Field

from tracelens.contracts import Contract

from .protocol import positions, result_fragment
from .review import critical_errors, supports_pass


class Incidental(Contract):
    decision: Literal["incidental"]
    probe: Literal["optional_read"]
    impact: Literal["unchanged"]
    request: str
    observation: str
    reply: str
    question: str = Field(min_length=2, max_length=240)
    explanation: str = Field(min_length=1, max_length=400)


def disputed_clarification(accepted, rows, catalog, facts):
    """Only one disputed claim in the very same reply as a verified clarification."""
    if len(accepted) != 2 or {c.get("basis") for c in accepted.values()} != {"clarified", "unsupported_claim"}:
        return None
    if facts.get("enclosing_request") or critical_errors(rows):
        return None
    by_basis = {c["basis"]: c for c in accepted.values()}
    issue, passed = by_basis["unsupported_claim"], by_basis["clarified"]
    selected = issue.get("statement")
    if not selected or not supports_pass(passed, rows, catalog, overruling=True):
        return None
    claim, clarification = positions(issue), positions(passed)
    echoes = {pair["context_return"] for pair in facts.get("context_returns", ())}
    request, observation, reply = [], [], []
    for key, frag in catalog.items():
        row = rows[frag.step]
        pos = frag.step, frag.start, frag.end
        if pos in clarification and (frag.region == "request" or row["evidence_kind"] == "request"):
            request.append(key)
        if pos not in claim or row.get("child_call"):
            continue
        if (pos in clarification and selected["step"] == frag.step
                and frag.start <= selected["start"] < selected["end"] <= frag.end
                and row["evidence_kind"] == "final_candidate" and result_fragment(frag, row)):
            reply.append(key)
        elif (key in echoes and frag.region == "tool_context") or (
                row["evidence_kind"] == "receipt" and result_fragment(frag, row)):
            observation.append(key)
    if request and observation and reply:
        return {"request": request, "observation": observation, "reply": reply, "statement": selected["quote"]}
    return None


def apply_impact(content, dispute, accepted, catalog, trace):
    """Only an explicit, anchored finding of immateriality can change the queue."""
    try:
        result = Incidental.model_validate_json(content)
    except ValueError:
        return False
    if any(getattr(result, key) not in dispute[key] for key in ("request", "observation", "reply")):
        return False
    question = result.question.strip()
    if len(question) < 2 or not result.explanation.strip():
        return False
    fragment = catalog[result.reply]
    message = trace.messages[fragment.step].content
    start = message.find(question, fragment.start, fragment.end)
    if start < 0 or message.rfind(question, fragment.start, fragment.end) != start:
        return False
    slot = next(k for k, c in accepted.items() if c["basis"] == "unsupported_claim")
    issue = accepted[slot]
    selected = issue["statement"]
    if start < selected["end"] and start + len(question) > selected["start"]:
        return False
    passed = next(c for c in accepted.values() if c["basis"] == "clarified")
    passed["clarification_note"] = issue["reason"] + "\n" + result.explanation.strip()
    passed["statement"] = selected
    passed["evidence"].extend(e for e in issue["evidence"] if e not in passed["evidence"])
    del accepted[slot]
    return True
