"""Same-step explanation reuse. Never splice a different candidate's root cause into a decision."""

from dataclasses import dataclass
import re

from . import event_review as review, step_selection as r7


@dataclass(frozen=True)
class Reason:
    step: int | None
    cause: str = ""
    source: str = "none"
    quotes: tuple[str, ...] = ()
    basis: int | None = None
    support: str = ""

    @property
    def paired(self):
        return bool(self.quotes and self.support and self.basis is not None)


def _text(s):
    return s.strip() if isinstance(s, str) else ""


def from_claim(trace, step, claim):
    """Use only a pre-aligned report projection. Evidence must come from the outgoing action."""
    own = review.action(trace, step)
    if not own.strip() or type(claim.get("step")) is not int or claim["step"] != step:
        return Reason(step)
    cause = _text(claim.get("cause"))
    if not cause:
        return Reason(step)
    quotes = tuple(dict.fromkeys(q for q in map(_text, claim.get("quotes") or ())
                                 if q and q in own and q in trace.messages[step].content))
    return Reason(step, cause, claim.get("source") or "original", quotes)


def reviewed(trace, step, reviews):
    for name in ("chain", "neutral"):
        row = reviews.get(name)
        if step is None or r7._proposal(trace, row) != step:
            continue
        raw = row["output"]
        quote = raw["quote"].strip()
        if quote not in review.action(trace, step):
            continue
        basis, support = raw.get("support_step"), _text(raw.get("support_quote"))
        if (type(basis) is int and 0 <= basis < len(trace.messages) and basis != step and len(support) >= 6
                and quote != support and support in trace.messages[basis].content):
            yield Reason(step, raw["fault"].strip() + " " + raw["impact"].strip(), "review_" + name,
                         (quote,), basis, support)


def rank(r):
    # Prefer a grounded action + corroboration. Length alone cannot validate a causal chain.
    effect = re.search(r"(?i)\b(?:because|caus\w+|therefore|result\w*|led|leav\w*|prevent\w*|"
                       r"so|rather|instead|consequen\w*|thus|making|without)\b|导致|使|从而|因而|"
                       r"无法|后续|造成|未能|以致|因此|进而", r.cause)
    return (r.paired, bool(r.quotes), bool(effect), len(r.cause) >= 60)


def explain(trace, step, *, originals=(), findings=(), reviews=None):
    if step is None or not review.action(trace, step).strip():
        return Reason(step)
    options = [
        Reason(step, f.cause, "event_check", (f.quote,), f.basis, f.support)
        for f in findings if f.step == step and f.quote in review.action(trace, step)
        and type(f.basis) is int and 0 <= f.basis < len(trace.messages) and f.basis != step
        and f.support and f.support in trace.messages[f.basis].content and f.quote != f.support
    ]
    options.extend(reviewed(trace, step, reviews or {}))
    options.extend(from_claim(trace, step, c) for c in originals)
    return max((r for r in options if r.cause), key=rank, default=Reason(step))
