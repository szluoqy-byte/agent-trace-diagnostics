"""Check additional evidence for a selected failure without changing any engine report."""

from tracelens.trajectories.deepagent_observations import empty_delegation
from tracelens.trajectories.diagnostic_content import content_text, failed_finish, model_choice, obj
from tracelens.trajectories.execution_model import execution_trace
from tracelens.trajectories.protocols.deepagent import span_error
from .evidence import root_evidence


def matches(ref, step, content):
    quote = ref.get("quote")
    return (type(ref.get("step")) is int and ref["step"] == step and ref.get("original_matched") is True
            and ref.get("source_kind") in (None, "original") and isinstance(quote, str) and quote.strip()
            and (content is None or quote in content))


def _execution(data, messages):
    """Use the captured calls and the message addresses from this particular diagnosis."""
    if not data.get("deepagent"):
        return None
    try:
        return execution_trace({**data, "messages": messages}, hydrate=False)
    except (ValueError, TypeError, LookupError):
        return None


def _span_at(trace, step):
    ids = {edge.span_id for edge in trace.step_sources if edge.step == step and edge.primary}
    if len(ids) == 1:
        return next((span for span in trace.spans if span.span_id in ids), None)


def _failure_fields(span):
    if not span:
        return
    error = span_error(span.attributes, obj(span.output))
    if error:
        yield "[Error]\n" + content_text(error)
    finish = span.as_call().get("finish_reason")
    if failed_finish(finish) or finish in ("aborted", "cancelled", "canceled", "timeout"):
        yield "[Finish reason]\n" + finish


def _quotes_failure(span, content, ref):
    """Require the actual error section, even if an input contains the same text."""
    quote = ref["quote"]
    start = ref.get("start", content.find(quote))
    if type(start) is not int or start < 0 or not content.startswith(quote, start):
        return False
    for field in _failure_fields(span):
        location = content.rfind(field)
        if start <= location and location + len(field) <= start + len(quote):
            return True
    return False


def cited_failure(data, messages, synthesis):
    """A fallback excerpt must include an actual error field, not just its step or input."""
    step = synthesis["critical_step"]
    message = messages[step]
    if message.get("role") not in ("tool", "assistant"):
        return False
    content = message["content"]
    refs = [ref for event in synthesis["diagnosis"]["causal_chain"]
            if (ref := event.get("evidence")) and ref.get("role") == "candidate"
            and ref.get("engine") == synthesis["preferred_engine"] and matches(ref, step, content)]
    if not refs:
        return False
    # A plain tool response can itself be a structured result. Never search free text
    # or nested request parameters for error-like words.
    if message["role"] == "tool" and any(content.strip() == ref["quote"] for ref in refs):
        result = obj(content)
        if result.get("success") is True or result.get("status") in ("ok", "success", "completed"):
            return False
        if result.get("status") in ("failed", "error", "aborted", "timeout") or (
                result.get("success") is False and result.get("error")):
            return True
    trace = _execution(data, messages)
    span = _span_at(trace, step) if trace else None
    return any(_quotes_failure(span, content, ref) for ref in refs)


def _delegated_link(trace, messages, refs, steps):
    # Span order can differ from call order. Match roles first, then verify
    # the observed call ID, invocation, captured failure and final output.
    indexes = set(steps.values())
    if {messages[n].get("role") for n in indexes} != {"tool", "assistant"}:
        return None
    source = next(n for n in indexes if messages[n]["role"] == "tool")
    target = next(n for n in indexes if n != source)
    failed, reply = _span_at(trace, source), _span_at(trace, target)
    if not failed or not reply or reply.operation != "chat":
        return None
    if any(m.get("role") == "assistant" for m in messages[target + 1:]):
        return None
    agent = failed if failed.operation == "invoke_agent" else next(
        (s for s in trace.spans if s.span_id == failed.parent_span_id and s.operation == "invoke_agent"), None)
    if not agent or not any(_failure_fields(agent)) or not empty_delegation(trace, agent, reply, messages[target]["content"]):
        return None
    output = obj(model_choice(obj(reply.output)).get("message")).get("content")
    if not isinstance(output, str) or not output.strip():
        return None
    upstream = next((ref for name in refs if steps[name] == source for ref in refs[name]
                     if _quotes_failure(failed, messages[source]["content"], ref)), None)
    downstream = next((ref for name in refs if steps[name] == target for ref in refs[name]
                       if ref["quote"] in output), None)
    if not upstream or not downstream:
        return None
    return [{"event": "受委托的任务执行中断", "evidence": upstream},
            {"event": "收到空结果后给出最终答复", "evidence": downstream}]


def linked_events(data, messages, synthesis, engines, steps):
    """Require both candidates to be grounded in the same failure chain. A vote is insufficient."""
    step = synthesis["critical_step"]
    other, = set(steps.values()) - {step}
    refs = {name: [ref for ref in root_evidence(engine)
                   if matches(ref, steps[name], messages[steps[name]]["content"])]
            for name, engine in engines.items()}
    # A saved causal chain can already cite both engines' own original excerpts.
    # Neighbouring context and the list of candidates alone do not establish a link.
    chain = synthesis["diagnosis"]["causal_chain"]
    anchored = set()
    for item in chain:
        ref = item.get("evidence") or {}
        name = ref.get("engine")
        if name not in steps or ref.get("role") != "candidate" or not item.get("event"):
            continue
        if (matches(ref, steps[name], messages[steps[name]]["content"])
                and any(r["quote"] == ref["quote"] for r in refs[name])):
            anchored.add(steps[name])
    if anchored == {step, other}:
        return chain

    # Older syntheses can quote just the request prefix. Recover an explicit link
    # from the original execution, never from step order or similar descriptions.
    trace = _execution(data, messages)
    return _delegated_link(trace, messages, refs, steps) if trace else None
