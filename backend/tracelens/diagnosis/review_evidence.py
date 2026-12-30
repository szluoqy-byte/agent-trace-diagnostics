"""Check additional evidence for a selected failure without changing any engine report."""

from tracelens.trajectories.deepagent_observations import empty_delegation
from tracelens.trajectories.diagnostic_content import content_text, failed_finish, model_choice, obj
from tracelens.trajectories.execution_model import execution_trace
from tracelens.trajectories.protocols.deepagent import execution_payload, span_error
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


def anchored(ref, step, content):
    """An original quote at its recorded position, never an input echo or a nearby step."""
    if content is None or not matches(ref, step, content):
        return False
    start = ref.get("start", content.find(ref["quote"]))
    end = ref.get("end", start + len(ref["quote"]) if type(start) is int else None)
    if (type(start) is not int or start < 0 or end != start + len(ref["quote"])
            or not content.startswith(ref["quote"], start)):
        return False
    if content.startswith("[Span]\n"):
        # In a captured call the history and prompts precede the current result.
        boundary = content.rfind("\n\n[Span status code]\n")
        if boundary < 0:
            return False
        output = content.rfind("\n\n[Output]\n", 0, boundary)
        return start >= (output if output >= 0 else boundary)
    return True


def corroborated(messages, step, refs, supports):
    """Only a second, explicitly bound execution quote can corroborate a shared correction."""
    if not messages or step >= len(messages):
        return False
    for ref in supports:
        other = ref.get("step")
        if type(other) is not int or other == step or not 0 <= other < len(messages):
            continue
        source = messages[other]
        if (source.get("role") in ("assistant", "tool")
                and anchored(ref, other, source["content"])
                and ref["quote"].strip() not in messages[step]["content"]
                and all(r["quote"].strip() not in ref["quote"] for r in refs)):
            return True
    return False


def _error(span):
    return execution_payload(span_error(span.attributes, obj(span.output)))


def _same_failure(selected, other):
    """Accept an exact retry or a direct wrapper which propagates the selected failure."""
    error = _error(selected)
    if other.span_id == selected.parent_span_id:
        # A nested failure can be reported again by its caller. Compare the recorded
        # cause, never an echo of the child request in the parent's input.
        outer = _error(other)
        if error and outer:
            return error == outer or (
                isinstance(error, str) and len(error.strip()) >= 20 and error in str(outer))
        if not error and not outer:
            inner_finish = selected.as_call().get("finish_reason")
            outer_finish = other.as_call().get("finish_reason")
            if failed_finish(inner_finish) and failed_finish(outer_finish):
                inner = inner_finish.lower().replace("-", "_")
                outer = outer_finish.lower().replace("-", "_")
                return inner == outer or (outer == "content_filter" and inner in {
                    "ai_security_guard_input", "ai_security_guard_output"
                })
        return False
    return bool(selected.parent_span_id and selected.operation and selected.input and error
                and other.parent_span_id == selected.parent_span_id and other.name == selected.name
                and other.operation == selected.operation and other.input == selected.input
                and _error(other) == error)


def execution_support(data, messages, step, refs, alternatives):
    """Verify a failure from recorded fields, including retries and propagated errors."""
    if not messages or any(not 0 <= n < len(messages) for n in {step, *alternatives}):
        return False
    message = messages[step]
    content = message["content"]
    if message["role"] != "tool" or not any(anchored(r, step, content) for r in refs):
        return False
    if not content.startswith("[Span]\n"):
        result = obj(content)
        return (not alternatives and any(r["quote"].strip() == content.strip() for r in refs)
                and result.get("success") is not True and result.get("status") not in ("success", "completed", "ok")
                and (result.get("status") in ("failed", "error", "aborted", "timeout")
                     or (result.get("success") is False and bool(result.get("error")))))
    trace = _execution(data, messages)
    selected = _span_at(trace, step) if trace else None
    if not selected or not any(_failure_fields(selected)):
        return False
    for other, citations in alternatives.items():
        rival = _span_at(trace, other)
        if (not rival or not _same_failure(selected, rival)
                or not any(anchored(r, other, messages[other]["content"]) for r in citations)):
            return False
    return True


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
